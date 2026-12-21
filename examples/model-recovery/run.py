"""Run the local Skill with an isolated runtime and deterministic Codex simulator."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import time
from uuid import uuid4

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
SKILL = ROOT / "skills/polyflow/scripts/polyflow.py"


def read(path):
    return json.loads(path.read_text())


def save(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def snapshot(workspace):
    return {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in workspace.rglob("*") if p.is_file()}


def verify_delivery(status, final):
    assert status["run_id"] == final["run_id"]
    assert status["handoff"] == final["handoff"]
    assert status["handoff"]["original_writeback"] == "not_applied"
    assert status["result"]["status"] == "passed", final["reply"]
    folder = Path(status["artifacts_dir"])
    evidence = read(folder / "evidence.json")
    review = read(folder / "review.json")
    canonical = json.dumps(evidence, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    assert review["approved"] and evidence["gate"]
    assert hashlib.sha256(canonical).hexdigest() == review["evidence_id"] == status["result"]["evidence_id"]
    assert evidence["change_id"] == review["change_id"] == status["result"]["change_id"]
    assert hashlib.sha256((folder / "change.patch").read_bytes()).hexdigest() == evidence["patch_sha256"]
    cases = {}
    for version in ("baseline", "candidate"):
        report = evidence[version]
        cases[version] = {c["method_name"]: c["status"] for c in report["cases"]}
        assert report["executed"] == len(cases[version]) and not report["skipped"]
    assert cases["baseline"]["test_today"] == "failed"
    assert cases["candidate"] == {**cases["baseline"], "test_today": "passed"}
    assert set(cases["candidate"].values()) == {"passed"}
    return cases


def verify_recovery(timeline, status):
    progress = []
    for item in timeline:
        if "model_recovery" not in item:
            continue
        event, = item["model_recovery"]
        assert event["role"] == "coordinator" and event["max_attempts"] == 3
        if event["phase"] == "waiting":
            assert 0 <= event["remaining_seconds"] <= event["delay_seconds"] and event["retry_at"]
        # Multiple status polls during the same wait may report different countdowns.
        if not progress or (event["phase"], event["attempt"]) != (progress[-1]["phase"], progress[-1]["attempt"]):
            progress.append(event)
    assert [(r["phase"], r["attempt"]) for r in progress] == [
        ("waiting", 1), ("retrying", 2), ("waiting", 2), ("retrying", 3), ("recovered", 3)]
    assert [(r["reason"], r["next_model"], r["delay_seconds"]) for r in progress if r["phase"] == "waiting"] == [
        ("timeout", "demo-main", 5), ("server_overloaded", "demo-backup", 2)]
    assert timeline[-1]["model_recovery"] == status["model_recovery"] == [progress[-1]]
    assert progress[-1]["fallback"] and progress[-1]["model"] == "demo-backup"
    usage = status["usage"]["roles"]["coordinator"]
    assert usage["calls"] == 5 and usage["failed_calls"] == usage["technical_retry_calls"] == 2
    assert usage["rework_calls"] == 0 and usage["retry_wait_ms"] >= 7000
    return progress


def run(out, *, progress_demo=False):
    log = out / "events.jsonl"
    log.touch()
    binary = out / "fake-codex"
    command = shlex.join([sys.executable, "-IB", str(HERE / "fake_codex.py")])
    binary.write_text(f'#!/bin/sh\nexec {command} "$@"\n')
    binary.chmod(0o700)
    home = out / "installed"
    env = dict(PATH="/usr/bin:/bin:/usr/sbin:/sbin", HOME=str(out), TMPDIR=str(out),
               CODEX_HOME=str(out / "host"), CODEX_THREAD_ID=str(uuid4()),
               POLYFLOW_SKILL_HOME=str(home), POLYFLOW_RELEASE_DIR=str(out / "release"),
               ROLE_CODEX_BIN=str(binary), ROLE_CLAUDE_BIN=str(out / "disabled"),
               POLYFLOW_CODEX_TURN_TIMEOUT_SECONDS="2", DEMO_EVENTS=str(log),
               GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1")
    if progress_demo:
        env["DEMO_PROGRESS"] = "1"

    def call(*args):
        proc = subprocess.run([sys.executable, "-B", *args], env=env, cwd=out, text=True,
                              capture_output=True, timeout=50)
        if proc.returncode:
            raise RuntimeError(proc.stdout + proc.stderr)
        return proc.stdout

    def chat(*args):
        return json.loads(call(SKILL, *args))

    call(ROOT / "build_release.py", "0.0.1", out / "release")
    plan = chat("check")
    workspace = home / "sample/project"
    assert plan["workspace"] == str(workspace)
    chat("activate", "--sha256", plan["sha256"])
    state = home / "sample/state"
    cli = (Path(plan["target"]) / "manage.py", "--state", state)
    call(*cli, "set", "coordinator", "codex", "demo-main", "--fallback-model", "demo-backup")
    before = snapshot(workspace)
    if progress_demo:
        title = "请把发货天数为整数 0 时的提示改成「今天发货」，其他输入沿用现有行为。"
        run_id = chat("start", "--request-id", str(uuid4()), "--title", title)["run_id"]
        print(run_id, flush=True)
        summary = follow_progress(out, run_id, chat, call, cli)
        assert snapshot(workspace) == before
        assert [p.name for p in (state / "jobs").iterdir() if p.is_dir()] == [run_id]
        save(out / "summary.json", dict(summary, jobs=1, workspace_unchanged=True))
        return
    run_id = chat("start", "--request-id", str(uuid4()),
                  "--title", "请修改整数零天的发货提示，其他输入保持不变。")["run_id"]
    timeline = []

    def poll():
        last = None
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            status = chat("status")
            assert status["run_id"] == run_id
            recovery = status.get("model_recovery", [])
            key = status["job_state"], [(r["phase"], r["attempt"]) for r in recovery]
            if key != last:
                save(out / f"status-{len(timeline):02}.json", status)
                timeline.append(status)
                last = key
            if status["job_state"] != "running":
                return status
            time.sleep(0.1)
        raise TimeoutError(run_id)

    pending = poll()
    answer = ("answer", "--question-id", pending["pending_question"]["question_id"],
              "--answer", "整数零天显示「今天发货」。")
    accepted = chat(*answer)
    assert accepted["run_id"] == run_id
    final = poll()
    status = json.loads(call(*cli, "status", run_id))
    save(out / "terminal.json", status)
    assert final["job_state"] == "finished", final["reply"]
    cases = verify_delivery(status, final)
    progress = verify_recovery(timeline, status)
    duplicate = chat(*answer)
    save(out / "answers.json", [accepted, duplicate])
    assert duplicate["run_id"] == run_id
    assert chat("status")["job_state"] == "finished"
    assert len(status["result"]["clarifications"]) == 1
    assert snapshot(workspace) == before
    assert [p.name for p in (state / "jobs").iterdir() if p.is_dir()] == [run_id]
    events = [json.loads(line) for line in log.read_text().splitlines()]
    assert [e["stage"] for e in events] == [
        "question", "contract", "decisions", "decisions", "decisions", "developer", "tester", "reviewer"]
    assert len({e["thread"] for e in events}) == len(events)
    assert len({e["parent"] for e in events[1:]}) == 1
    attempts = events[2:5]
    assert [e["model"] for e in attempts] == ["demo-main", "demo-main", "demo-backup"]
    assert len({e["input_digest"] for e in attempts}) == 1
    gaps = [(b["time_ns"] - a["time_ns"]) // 1_000_000 for a, b in zip(attempts, attempts[1:])]
    assert gaps[0] >= 6900 and gaps[1] >= 2000  # First gap also includes the 2s model timeout.
    summary = dict(run_id=run_id, jobs=1, replayed_answer=duplicate["run_id"], simulated_roles=True,
                   stages=[e["stage"] for e in events], progress=progress, attempt_start_gaps_ms=gaps,
                   coordinator=status["usage"]["roles"]["coordinator"], cases=cases,
                   approved=status["result"]["review_passed"], workspace_unchanged=True,
                   handoff=status["handoff"])
    save(out / "summary.json", summary)
    print(json.dumps(summary, ensure_ascii=False, indent=2))


def follow_progress(out, run_id, chat, call, cli):
    """Only wait advances the observer. A status query should never consume events."""
    cursor = 0
    notices = []
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        result = chat("wait", "--run-id", run_id, "--after", str(cursor))
        assert result["run_id"] == run_id
        save(out / f"wait-{cursor:02}.json", result)
        for item in result["notifications"]:
            assert item["seq"] == cursor + 1 and item["message"].strip()
            cursor = item["seq"]
            notices.append(item)
            print(cursor, item["message"], flush=True)
        assert result["cursor"] == cursor
        if any(item["kind"] == "waiting" for item in result["notifications"]):
            now = chat("status")
            assert now["run_id"] == run_id and now["progress"]["cursor"] >= cursor
            save(out / f"status-{cursor:02}.json", now)
        if result["job_state"] != "running":
            break
    else:
        raise TimeoutError(run_id)
    replay = chat("wait", "--run-id", run_id, "--after", str(cursor))
    assert replay["run_id"] == run_id and replay["cursor"] == cursor and not replay["notifications"]
    save(out / "replay.json", replay)
    final = chat("status")
    save(out / "status.json", final)
    status = json.loads(call(*cli, "status", run_id))
    save(out / "terminal.json", status)
    cases = verify_delivery(status, final)
    first = Path(status["artifacts_dir"]) / "attempts/01"
    rejected, old = read(first / "review.json"), read(first / "evidence.json")
    assert old["gate"] and not rejected["approved"] and rejected["test_brief"]
    assert old["change_id"] == rejected["change_id"] != status["result"]["change_id"]
    assert old["candidate"]["executed"] == 5 and old["candidate"]["failures"] == 0
    assert old["baseline"]["executed"] == 5 and old["baseline"]["failures"] == 1
    assert all(c["method_name"] != "test_string_zero" for c in old["candidate"]["cases"])
    assert cases["baseline"]["test_string_zero"] == cases["candidate"]["test_string_zero"] == "passed"
    records = [json.loads(row) for row in (out / "events.jsonl").read_text().splitlines()]
    assert [r["stage"] for r in records] == ["contract"] * 3 + ["developer", "tester", "reviewer"] * 2
    assert [r["model"] for r in records[:3]] == ["demo-main", "demo-main", "demo-backup"]
    assert len({r["input_digest"] for r in records[:3]}) == len({r["parent"] for r in records}) == 1
    assert len({r["thread"] for r in records}) == len(records)
    assert [n["reason"] for n in notices if n["kind"] == "waiting"] == ["timeout", "server_overloaded"]
    kinds = [n["kind"] for n in notices]
    assert kinds.count("retry_started") == 2 and kinds.count("recovered") == 1
    assert kinds.count("review_returned") == kinds.count("completed") == 1
    assert kinds.index("recovered") < kinds.index("review_returned") < kinds.index("completed")
    started = [n["role"] for n in notices if n["kind"] == "role_started"]
    assert started == ["coordinator"] + ["developer", "tester", "reviewer"] * 2
    assert final["progress"]["cursor"] == cursor and final["progress"]["events"] == notices
    assert final["progress"]["retries"] == 2 and final["progress"]["review_rounds"] == 1
    assert rejected["reason"] in final["reply"] and "demo-backup" in final["reply"]
    assert [(e["baseline"]["failures"], e["candidate"]["executed"], e["candidate"]["failures"])
            for e in final["progress"]["events"] if e["kind"] == "checks"] == [(1, 5, 0), (1, 6, 0)]
    return dict(run_id=run_id, simulated_roles=True, notifications=notices, cases=cases,
                review_returned=rejected["reason"], approved=status["result"]["review_passed"],
                usage=status["usage"]["total"], replayed_notifications=replay["notifications"])


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Run without -O so verification is enabled.")
    parser = argparse.ArgumentParser()
    parser.add_argument("--progress", action="store_true", help="演示普通工单的事件通知与首审退回。")
    args = parser.parse_args()
    os.umask(0o077)
    output = Path(tempfile.mkdtemp(prefix="polyflow-model-recovery-")).resolve()
    print(output, flush=True)
    run(output, progress_demo=args.progress)
