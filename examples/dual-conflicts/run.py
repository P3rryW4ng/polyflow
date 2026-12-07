"""Exercise the actual job service with logistics fixtures and optional live repair."""
import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import subprocess
import sys
from threading import Barrier
from unittest.mock import patch

TOOL = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(TOOL))

from common import canonical, git, read, save, sha
from workflow import checkpoint_diff
import server

from cases import ANSWERS, CASES, QUESTION, TITLE, fixture_role, seed


def start_worker(job, active, initial):
    # Keep the real worker and locks. Only the subprocess entry point supplies fixture role replies.
    subprocess.Popen([sys.executable, "-B", __file__, "--worker", job.name],
                     pass_fds=(active.fileno(),), stdin=subprocess.DEVNULL, start_new_session=True)


def worker(run_id):
    from providers import call_role as live
    case = os.environ["POLYFLOW_EXAMPLE_CASE"]
    parallel_start = Barrier(2) if case.startswith("dependency") else None

    def role_call(backend, model, role, payload, schema):
        if case == "content-conflict" and os.environ.get("POLYFLOW_EXAMPLE_LIVE") == "1" and role == "developer" and "git_conflicts" in payload:
            return live(backend, model, role, payload, schema)
        if parallel_start is not None and role == "developer":
            parallel_start.wait(timeout=10)
        return fixture_role(case, role, payload)

    with patch("providers.call_role", side_effect=role_call):
        server.work(run_id)


def call(name, **arguments):
    response = server.dispatch({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                "params": {"name": name, "arguments": arguments}})["result"]
    if response.get("isError"):
        raise RuntimeError(response["content"][0]["text"])
    return json.loads(response["content"][0]["text"])


def wait(run_id):
    for _ in range(42):
        status = call("status", run_id=run_id, wait_seconds=10)
        if status["state"] != "running":
            if status["state"] != "finished":
                raise AssertionError(status)
            return status
    raise RuntimeError("Worker did not finish in time.")


def verify_final(repo, base, report, out):
    commit = report["final_commit"]
    review = report["review"]
    regression = report["final_regression"]
    binding = read(out / "review-context.json")["binding"]
    evidence = read(out / "evidence.json")
    assert report["candidate_commit"] == commit == review["commit"] == regression["commit"] == binding["commit"]
    assert git(repo, "rev-parse", report["branch"]).stdout.decode().strip() == commit
    actual = git(repo, "rev-list", "--parents", "-1", commit).stdout.decode().split()
    parents = report.get("merge_parents") or [report["preceding_commit"]]
    assert actual == [commit, *parents]
    assert sha(checkpoint_diff(repo, base, commit).encode()) == binding["patch_sha256"] == report["diff_sha256"]
    assert sha(canonical(evidence)) == review["evidence_id"] == binding["evidence_id"]
    assert sha((out / "regression/summary.json").read_bytes()) == evidence["regression_sha256"]
    assert review["approved"] and review["standards_met"] and regression["status"] == "passed"
    assert all(c["passed"] for c in review["checks"])
    assert all(c["status"] == "passed" for c in regression["integration_test"]["cases"])
    return binding


def run_case(root, name, live):
    folder = root / name
    folder.mkdir()
    repo, inputs, state = (folder / item for item in ("project", "inputs", "state"))
    base = seed(TOOL, repo, inputs, name)
    state.mkdir(mode=0o700)
    roles = {role: {"backend": "codex", "model": "fixture"} for role in server.ROLES}
    if live:
        roles["developer"]["model"] = "gpt-6.2-sol"
    server.save_json(state / "config.json", {"workspace": str(repo), "input_root": str(inputs), "roles": roles})
    env = {"POLYFLOW_STATE": str(state), "POLYFLOW_EXAMPLE_CASE": name, "POLYFLOW_EXAMPLE_LIVE": str(int(live)),
           "POLYFLOW_CODEX_REASONING_EFFORT": "low", "POLYFLOW_CODEX_TURN_TIMEOUT_SECONDS": "300"}
    with patch.dict(os.environ, env), patch("server._launch_worker", side_effect=start_worker):
        job = call("start_job", title=TITLE, files=["card.txt"] if name in ANSWERS else [],
                   subtask_concurrency=2, request_id=name)
        run_id = job["run_id"]
        first = wait(run_id)
        status = first
        pause = None
        if name in ANSWERS:
            paused = first["result"]
            assert paused["status"] == "needs_clarification" and paused["questions"] == [QUESTION]
            assert "final_commit" not in paused and paused["steps"] == []
            assert not (state / "jobs" / run_id / "worktrees.json").exists()
            before = call("get_usage", run_id=run_id)["usage"]
            assert len(before["operations"]) == 1 and before["operations"][0]["role"] == "coordinator"
            try:
                call("apply_change", run_id=run_id, confirmed=True)
            except RuntimeError:
                pass
            else:
                raise AssertionError("Paused job accepted writeback")
            pause = {"run_id": run_id, "status": paused["status"], "questions": paused["questions"],
                     "question_id": paused["question_id"], "operations": before["operations"],
                     "worktrees_created": False, "delivery_available": False}
            reply = {"run_id": run_id, "question_id": paused["question_id"], "answer": ANSWERS[name]}
            try:
                call("answer_job", **{**reply, "question_id": "0" * 64})
            except RuntimeError:
                pass
            else:
                raise AssertionError("Unknown question accepted an answer")
            assert call("answer_job", **reply)["run_id"] == run_id
            assert call("answer_job", **reply)["run_id"] == run_id
            status = wait(run_id)
            assert call("answer_job", **reply)["result"] == status["result"]
            try:
                call("answer_job", **{**reply, "answer": "另一个答案"})
            except RuntimeError:
                pass
            else:
                raise AssertionError("Conflicting answer replaced the original")
        details = call("get_usage", run_id=run_id)
    report = status["result"]
    out = Path(status["artifacts_dir"])
    evidence = {"run_id": run_id, "base_commit": base, "status": report["status"], "report": report,
                "usage": details["usage"]}
    expected = {"dependency-fails": "dependency_failed", "conflict-loses-shipping": "regression_failed",
                "conflict-loses-package": "regression_failed"}.get(name, "dual_subtasks_passed")
    if report["status"] != expected:
        raise AssertionError(report)
    assert git(repo, "rev-parse", "HEAD").stdout.decode().strip() == base
    if expected == "dual_subtasks_passed":
        evidence["review_binding"] = verify_final(repo, base, report, out)
    else:
        assert "final_commit" not in report and "review" not in report
        assert git(repo, "rev-parse", report["branch"]).stdout.decode().strip() == base
    if name == "shared-tests":
        assert report["merge_attempt"]["shared_paths"] == ["tests/test_labels.py"]
        assert report["merge_attempt"]["exit_code"] == 0 and not report["resolution_calls"]
        for step in report["steps"]:
            diff = checkpoint_diff(repo, base, step["commit"])
            assert "diff --git a/tests/test_labels.py b/tests/test_labels.py" in diff
        evidence["new_test_names"] = [f'{c["class_name"]}.{c["method_name"]}' for c in report["final_regression"]["cases"]
                                      if c["method_name"] in {"test_integer_zero_ships_today", "test_package_for_counts"}]
        assert len(evidence["new_test_names"]) == 2
    if name.startswith("dependency"):
        dependency = report["recovery"]
        assert dependency["import"]["module"] == "dispatch.text" and dependency["import"]["symbol"] == "render_label"
        assert sha((out / "B/change.patch").read_bytes()) == dependency["patch_sha256"]
        assert sha((out / "B/tester.patch").read_bytes()) == dependency["tester_patch_sha256"]
        assert sha((out / "B/candidate/check.log").read_bytes()) == dependency["on_base"]["log_sha256"]
        failed_patch = (out / "B/change.patch").read_text(encoding="utf-8")
        evidence["first_B_patch"] = failed_patch
        log = (out / "B/candidate/check.log").read_text(encoding="utf-8")
        evidence["first_B_failure"] = [line for line in log.splitlines()
                                       if line.startswith(("ModuleNotFoundError:", "ImportError:"))]
        calls = {r["instance"]: r for r in details["usage"]["operations"] if r["role"] == "developer"}
        assert max(calls[k]["started_at"] for k in ("A:developer", "B:developer")) < min(
            calls[k]["ended_at"] for k in ("A:developer", "B:developer"))
        if name == "dependency":
            assert dependency["retest"]["status"] == "passed" and dependency["retest"]["declared_passed"]
            assert dependency["commit"] == report["final_commit"] and report["preceding_commit"] == report["steps"][0]["commit"]
            assert report["steps"][1]["parent_commit"] == report["steps"][0]["commit"]
            replay = read(out / "dependency/evidence.json")
            assert replay["candidate_commit"] == dependency["commit"] and replay["base_commit"] == report["preceding_commit"]
            assert replay["baseline_commit"] == base and replay["original_evidence_id"] == report["attempts"][1]["evidence_id"]
            assert any(r["instance"] == "B:tester" and r["attempt"] == 2 and r["rework"] == "dependency_retest"
                       for r in details["usage"]["operations"])
        else:
            assert dependency["on_provider"]["status"] == "tests_failed"
            log = (out / "dependency/on-provider/suite/check.log").read_text(encoding="utf-8")
            evidence["on_provider_failure"] = [line for line in log.splitlines() if line.startswith("AssertionError:")]
    if name == "content-conflict" or name.startswith("conflict-loses-"):
        assert report["merge_attempt"]["exit_code"] == 1 and report["merge_attempt"]["paths"] == ["src/dispatch/text.py"]
        assert any("CONFLICT" in message for message in report["merge_attempt"]["messages"])
        resolver, tester = report["resolution_calls"]
        assert resolver["role"] == "developer" and tester["role"] == "tester"
        assert sha((out / "resolution.patch").read_bytes()) == report["recovery"]["patch_sha256"]
        evidence["resolution_patch"] = (out / "resolution.patch").read_text(encoding="utf-8")
        if live:
            assert resolver["model"] == "gpt-6.2-sol" and resolver["model_source"] != "synthetic_fixture"
            assert resolver["usage"]["total_tokens"] > 0
        else:
            assert resolver["model_source"] == "synthetic_fixture"
        if expected == "regression_failed":
            assert any(c["status"] in {"failed", "error"} for c in report["final_regression"]["integration_test"]["cases"])
    if pause:
        evidence["pause"] = pause
        assert report["clarifications"][0]["answer"] == ANSWERS[name]
        assert [c["attempt"] for c in report["model_calls"] if c["role"] == "coordinator"] == [1, 2]
        acceptance = report["split"][1]["contract"]["acceptance"][-1]
        assert any(c["ref"] == "answer-1" and c["quote"] == ANSWERS[name] for c in acceptance["evidence"])
    return evidence


def run(output, names, live):
    output.mkdir(mode=0o700)
    scenarios = {}
    for name in names:
        evidence = run_case(output, name, live and name == "content-conflict")
        scenarios[name] = evidence
        save(output / "observed.json", {"tool_parent": git(TOOL, "rev-parse", "HEAD").stdout.decode().strip(),
                                      "observed_at": datetime.now().astimezone().isoformat(), "cases": scenarios})
        print(name, evidence["status"], evidence["report"].get("final_commit", ""), flush=True)
    return scenarios


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worker")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--case", action="append", choices=CASES)
    parser.add_argument("--live-resolution", action="store_true")
    args = parser.parse_args()
    if args.worker:
        worker(args.worker)
    elif args.output:
        run(args.output.resolve(), args.case or CASES, args.live_resolution)
    else:
        parser.error("--output is required")
