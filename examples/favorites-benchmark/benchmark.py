"""One matched Android trial. Run prepare, direct, polyflow and report in that order."""
import argparse
from collections import Counter
import json
from pathlib import Path
import shutil
import subprocess
import sys
import time
import tomllib

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
LIFECYCLE = HERE.parent / "favorites-lifecycle"
sys.path[:0] = [str(LIFECYCLE), str(ROOT), str(ROOT / "adapters/android")]
import run as fixture
from common import git, materialize, read, safe_path, save, sha
from gradle_runner import run_gradle

MODEL = "gpt-6.2-sol"
JUDGE = "gpt-6.2-astra"
TEST = "app/src/test/java/example/favorites/HoldoutFavoritesTest.java"
TASK = {"gradle_task": ":app:testDebugUnitTest", "module_dir": "app", "gradle_version": "8.13"}
RULES = ("behavior", "ownership", "tests", "scope")
OPTIONS = {"type": "object", "properties": {**{k: {"type": "boolean"} for k in RULES}, "reason": {"type": "string"}},
           "required": [*RULES, "reason"], "additionalProperties": False}


def require(value, message):
    if not value:
        raise ValueError(message)


def milliseconds(start):
    return (time.monotonic_ns() - start) // 1_000_000


def title():
    return (LIFECYCLE / "request.txt").read_text().strip()


def plan(base, tree):
    return {"base": base, "tree": tree, "request_sha256": sha(title().encode()),
            "holdout_sha256": sha((HERE / "HoldoutFavoritesTest.java").read_bytes()),
            "rubric_sha256": sha((HERE / "review.txt").read_bytes()), "roles": MODEL, "client": MODEL,
            "external_reviewer": JUDGE, "coordinator": "extract-check-v1",
            "order": ["direct", "polyflow"], "gradle": TASK, "trials_per_arm": 1}


def prepare(root):
    require(not root.exists() or not any(root.iterdir()), "Use a fresh output directory.")
    root.mkdir(parents=True, exist_ok=True)
    ready = fixture.prepare(root / "flow", "extract-check-v1")
    model_map = {r: {"backend": "codex", "model": MODEL} for r in ready["roles"]}
    fixture.rpc(root / "flow", "set_roles", {"roles": model_map})
    require(fixture.rpc(root / "flow", "get_roles", {})["roles"] == model_map, "Role binding changed.")
    git(root, "clone", "-q", "--no-local", str(root / "flow/project"), str(root / "direct-project"))
    (root / "direct-project/.git/info/exclude").write_text(".gradle/\nbuild/\nlocal.properties\n")
    save(root / "plan.json", plan(ready["base"], ready["tree"]))


def cli_counts(events):
    terminals = [e for e in events if e.get("type") in {"turn.completed", "turn.failed"}]
    started = sum(e.get("type") == "turn.started" for e in events)
    turns = max(started, len(terminals), 1)
    valid = []
    for event in terminals:
        u = event.get("usage")
        if not isinstance(u, dict) or not all(type(u.get(k)) is int and u[k] >= 0 for k in ("input_tokens", "output_tokens")):
            continue
        valid.append(u)
    inputs = sum(x["input_tokens"] for x in valid)
    outputs = sum(x["output_tokens"] for x in valid)
    coverage = {"turns": turns, "reported_turns": len(valid), "known_tokens": inputs + outputs}
    usage = None
    if turns == len(valid):
        cached_known = all(type(x.get("cached_input_tokens")) is int and 0 <= x["cached_input_tokens"] <= x["input_tokens"]
                           for x in valid)
        usage = {"input_tokens": inputs, "output_tokens": outputs,
                 "cached_input_tokens": sum(x["cached_input_tokens"] for x in valid) if cached_known else None,
                 "total_tokens": inputs + outputs}
        for metric, parent in (("cache_write_input_tokens", "input_tokens"), ("reasoning_output_tokens", "output_tokens")):
            reported = all(type(x.get(metric)) is int and 0 <= x[metric] <= x[parent] for x in valid)
            usage[metric] = sum(x[metric] for x in valid) if reported else None
    return usage, coverage


def read_events(path):
    events = []
    with path.open() as stream:
        for line in stream:
            if line.strip():
                try:
                    events.append(json.loads(line))
                except ValueError:
                    if line.endswith("\n"):
                        raise
    return events


def codex(cwd, model, prompt, destination, *, write=False, schema=None, connection=None):
    command = ["codex", "exec", "--json", "--ephemeral", "--ignore-user-config", "--skip-git-repo-check",
               "-s", "workspace-write" if write else "read-only", "-m", model, "-C", str(cwd),
               "-c", "skills.include_instructions=false", "-c", "project_doc_max_bytes=0"]
    for option in ("multi_agent", "plugins", "apps", "hooks"):
        command.extend(["--disable", option])
    if schema is not None:
        command.extend(["--output-schema", str(schema)])
    if connection:
        config = tomllib.loads((cwd / ".codex/config.toml").read_text())["mcp_servers"]["polyflow"]
        settings = {"command": config["command"], "args": config["args"], "enabled_tools": ["start_job"],
                    "tools.start_job.approval_mode": "approve", **{"env." + k: v for k,v in config["env"].items()}}
        for k, v in settings.items():
            command.extend(["-c", "mcp_servers.polyflow." + k + "=" + json.dumps(v, ensure_ascii=False)])
    started = time.monotonic_ns()
    error = None
    exit_code = None
    try:
        with (destination / "events.jsonl").open("w") as output, (destination / "stderr.log").open("w") as err:
            proc = subprocess.run([*command, "-"], cwd=cwd, input=prompt, text=True, stdout=output, stderr=err, timeout=1400)
            exit_code = proc.returncode
    except (OSError, subprocess.TimeoutExpired) as exc:
        error = type(exc).__name__
    elapsed = milliseconds(started)
    events = read_events(destination / "events.jsonl")
    usage, coverage = cli_counts(events)
    operations = Counter(x["item"]["type"] for x in events if x.get("type") == "item.completed")
    receipt = {"model_requested": model, "elapsed_ms": elapsed, "operations": dict(operations),
               "usage": usage, "coverage": coverage, "exit_code": exit_code}
    save(destination / "receipt.json", receipt)
    require(error is None and exit_code == 0 and any(x.get("type") == "turn.completed" for x in events), "Codex call failed.")
    return receipt, [e["item"] for e in events if e.get("type") == "item.completed"]


def direct(root, folder):
    repo = root / "direct-project"
    prompt = (title() + "\n请作为直接在本地项目开发的 Codex，读取现有项目、QUALITY.md 与 app/PUBLIC-API.md，"
              "在当前目录实现源码并编写对应 JVM 回归测试，保留原回归。可按需要检查自己的改动；"
              "交付后统一验收程序将用 Gradle 验证旧实现失败、新实现通过，并独立评审。只改本项目；无需提交、安装软件或联网查资料。")
    session, _ = codex(repo, MODEL, prompt, folder, write=True)
    git(repo, "add", "-N", "--", ".")
    patch = git(repo, "diff", "--full-index", "--binary", read(root / "plan.json")["base"]).stdout
    return patch, {"direct_codex": session}


def polyflow(root, folder):
    flow = root / "flow"
    request_id = "favorites-meter-pair" if folder.name == "polyflow" else "favorites-meter-pair-recovery-2"
    args = {"title": title(), "files": [], "request_id": request_id}
    prompt = "使用 polyflow.start_job 恰好一次，传入以下 JSON 参数，得到编号即返回。\n" + json.dumps(args, ensure_ascii=False)
    session, items = codex(flow / "state/console", MODEL, prompt, folder, connection=True)
    calls = [x for x in items if x.get("type") == "mcp_tool_call"]
    require(len(calls) == 1 and calls[0]["tool"] == "start_job" and calls[0]["server"] == "polyflow"
            and calls[0]["status"] == "completed" and not calls[0]["result"].get("isError"), "Dispatch failed.")
    seen = calls[0]["arguments"]
    require((json.loads(seen) if isinstance(seen, str) else seen) == args, "Dispatch arguments differ.")
    run_id = json.loads(calls[0]["result"]["content"][0]["text"])["run_id"]
    while True:
        status = fixture.rpc(flow, "status", {"run_id": run_id, "wait_seconds": 15})
        if status["state"] != "running":
            break
    save(folder / "native-status.json", status)
    detailed = fixture.rpc(flow, "get_usage", {"run_id": run_id})
    save(folder / "native-usage.json", detailed)
    usage = detailed["usage"]
    operations = usage.get("operations", [])
    require(usage["availability"] == "recorded" and len(operations) == usage["total"]["calls"]
            and all(v == status["usage"][k] for k,v in usage.items() if k != "operations"), "MCP usage disagrees with status.")
    require(status["state"] == "finished" and status["result"]["status"] == "passed", "Native workflow did not pass.")
    calls = status["result"]["model_calls"]
    require(calls and all(call["receipt"]["model"] == MODEL for call in calls if "receipt" in call),
            "A job role returned a different model.")
    patch = (flow / "state/jobs" / run_id / "artifacts/change.patch").read_bytes()
    require(sha(patch) == status["result"]["patch_sha256"], "Wrong native candidate.")
    return patch, {"dispatch_codex": session, "native_usage": usage}


def snapshot(root, base, destination):
    destination.mkdir()
    repo = root / "flow/project"
    names = git(repo, "ls-tree", "-rz", "--name-only", base).stdout.decode().split("\0")
    materialize(destination, {n: (git(repo, "show", base + ":" + safe_path(n)).stdout, False) for n in names if n})


def gate(root, folder, patch, base):
    candidate = folder / "candidate"
    red = folder / "baseline"
    for project in (red, candidate):
        snapshot(root, base, project)
    git(candidate, "init", "-q", "--template=")
    git(candidate, "add", "-f", "--", ".")
    source_tree = git(candidate, "write-tree").stdout.decode().strip()
    require(source_tree == read(root / "plan.json")["tree"], "Gate input differs from plan.")
    git(candidate, "apply", "--index", "-", data=patch)
    candidate_tree = git(candidate, "write-tree").stdout.decode().strip()
    modes = git(candidate, "ls-tree", "-rz", candidate_tree).stdout.split(b"\0")
    require(all(row.startswith((b"100644 blob ", b"100755 blob ")) for row in modes if row), "Unexpected candidate file mode.")
    names = git(candidate, "diff", "--cached", "--name-only", source_tree).stdout.decode().splitlines()
    require(names and all(n.startswith(("app/src/main/", "app/src/test/")) for n in names), "Unexpected changed paths.")
    shutil.copytree(candidate / "app/src/test", red / "app/src/test", dirs_exist_ok=True)
    existing_class = "example.favorites.HomeRegressionTest"
    existing_method = "homeStillShowsOriginalContent"
    host_test = candidate / TEST
    require(not host_test.exists(), "Name collision with sealed test suite.")
    host_test.write_bytes((HERE / "HoldoutFavoritesTest.java").read_bytes())
    started = time.monotonic_ns()
    baseline = run_gradle(red, TASK, folder / "gradle-red")
    green = run_gradle(candidate, TASK, folder / "gradle-green")
    gate_time = milliseconds(started)
    original = (existing_class, existing_method)
    red_keys = {(c["class_name"], c["method_name"]) for c in baseline["cases"] if c["status"] == "failed"}
    green_keys = {(c["class_name"], c["method_name"]) for c in green["cases"] if c["status"] == "passed"}
    hidden = {("example.favorites.HoldoutFavoritesTest", m) for m in
              ("initialHomeAndTabOrder","preservesTitlesOrderAndMultiplicity","emptyCollectionHasZeroRows","switchingBackRestoresHome")}
    tests_ok = (baseline["status"] == "tests_failed" and bool(red_keys - {original}) and original not in red_keys
                and green["status"] == "passed" and green["skipped"] == 0 and red_keys <= green_keys
                and {original} | hidden <= green_keys)
    test_evidence = {"baseline": {k:baseline[k] for k in ("status","executed","failures","skipped","cases")},
                     "candidate": {k:green[k] for k in ("status","executed","failures","skipped","cases")}}
    evidence = {"requirement": title(), "project_rule": (candidate / "QUALITY.md").read_text(),
                "public_api": (candidate / "app/PUBLIC-API.md").read_text(), "actual_diff": patch.decode(),
                "candidate_production": {str(p.relative_to(candidate)):p.read_text()
                                         for p in sorted((candidate / "app/src/main").rglob("*.java"))},
                "gradle": test_evidence}
    judge_dir = folder / "judge"
    judge_dir.mkdir()
    isolated = judge_dir / "empty"
    isolated.mkdir()
    save(judge_dir / "schema.json", OPTIONS)
    receipt, events = codex(isolated, JUDGE, (HERE / "review.txt").read_text() + "\n" + json.dumps(evidence,ensure_ascii=False),
                            judge_dir, schema=judge_dir / "schema.json")
    require(all(e["type"] in ("agent_message","reasoning") for e in events), "External reviewer used an unexpected tool.")
    decision = json.loads(next(e["text"] for e in reversed(events) if e["type"] == "agent_message"))
    return {"accepted":tests_ok and all(decision[k] is True for k in RULES), "candidate_tree":candidate_tree,
            "changed_files":names, "patch_sha256":sha(patch), "gradle_elapsed_ms":gate_time,
            "external_tests": {part: {k:v for k,v in data.items() if k != "cases"} for part,data in test_evidence.items()},
            "common_holdout_tests_passed": len(hidden & green_keys), "review":decision, "judge":receipt}


def run(root, arm):
    fixed = read(root / "plan.json")
    require(fixed == plan(fixed["base"], fixed["tree"]), "Fixture or rubric changed.")
    project = root / ("direct-project" if arm == "direct" else "flow/project")
    require(fixture.text_git(project, "rev-parse", "HEAD") == fixed["base"]
            and fixture.text_git(project, "rev-parse", "HEAD^{tree}") == fixed["tree"]
            and not git(project, "status", "--porcelain", "--untracked-files=all").stdout, "Arm needs the clean frozen baseline.")
    if arm != "direct":
        read(root / "direct/result.json")
        binding = fixture.rpc(root / "flow", "get_roles", {})["roles"]
        require(all(v == {"backend": "codex", "model": MODEL} for v in binding.values())
                and fixture.rpc(root / "flow", "get_coordinator_strategy", {})["coordinator_strategy"] == fixed["coordinator"],
                "Job configuration differs from the frozen trial.")
    if arm == "retry-polyflow":
        require(read(root / "polyflow/result.json")["accepted"] is False, "Only a failed primary arm can be followed up.")
    folder = root / arm
    folder.mkdir(exist_ok=False)
    save(folder / "coordinator-version.json", {"source_sha256": sha((ROOT / "coordinator_strategy.py").read_bytes())})
    started = time.monotonic_ns()
    summary = {"arm": arm, "accepted": False}
    stage = "development"
    try:
        patch, engine = (direct if arm == "direct" else polyflow)(root, folder)
        summary["development_elapsed_ms"] = milliseconds(started)
        summary.update(engine)
        (folder / "submitted.patch").write_bytes(patch)
        stage = "common_acceptance"
        summary.update(gate(root, folder, patch, fixed["base"]))
        if not summary["accepted"]:
            summary["problem"] = "common_acceptance_rejected"
    except Exception as exc:
        summary["problem"] = stage + "_failed"
        save(folder / "local-error.json", {"stage": stage, "exception": type(exc).__name__, "message": str(exc)})
        raise
    finally:
        summary["elapsed_ms"] = milliseconds(started)
        save(folder / "result.json", summary)
    print(arm, summary["accepted"], summary["elapsed_ms"], flush=True)


def public_cli(directory):
    events = directory / "events.jsonl"
    if not events.exists():
        return None
    reply = read(directory / "receipt.json") if (directory / "receipt.json").exists() else {}
    counts, coverage = cli_counts(read_events(events))
    if "usage" in reply:
        saved = reply["usage"]
        require((saved is None and counts is None) or
                (isinstance(saved, dict) and counts is not None and all(counts[k] == v for k, v in saved.items())),
                "Saved CLI token counts differ from actual events.")
    return {**reply, "usage": counts, "coverage": coverage}


def public_report(root):
    fixed = read(root / "plan.json")
    require(fixed == plan(fixed["base"], fixed["tree"]), "Frozen inputs no longer match.")
    arms = {}
    for arm in (["direct", "polyflow", "retry-polyflow"] if (root / "retry-polyflow/result.json").is_file() else fixed["order"]):
        directory = root / arm
        result = read(directory / "result.json")
        work = public_cli(directory)
        judge = public_cli(directory / "judge")
        native = result.get("native_usage", {})
        if not native and (directory / "native-status.json").exists():
            native = read(directory / "native-status.json").get("usage", {})
        stages = [r for r in (work, judge) if r is not None]
        known = sum(x["coverage"]["known_tokens"] for x in stages)
        missing = sum(x["coverage"]["turns"] - x["coverage"]["reported_turns"] for x in stages)
        if arm != "direct":
            if native.get("availability") == "recorded":
                known += native["total"]["known_tokens"]
                missing += native["total"]["missing_usage_calls"]
            else:
                missing += 1
        total = known if stages and missing == 0 else None
        output = {k: result[k] for k in ("accepted", "problem", "development_elapsed_ms", "elapsed_ms", "candidate_tree", "changed_files",
                  "patch_sha256", "external_tests", "common_holdout_tests_passed", "gradle_elapsed_ms") if k in result}
        output["client"] = work
        output["external_reviewer"] = judge
        output["review_checks"] = {key: result["review"][key] for key in RULES} if "review" in result else None
        output["total_tokens"] = total
        output["known_tokens"] = known
        output["missing_counts"] = missing
        if arm != "direct" and (directory / "native-status.json").exists():
            status = read(directory / "native-status.json")
            output["native_outcome"] = {"run_id": status["run_id"], "state": status.get("state"),
                                        "status": status.get("result", {}).get("status"),
                                        "failed_stage": status.get("result", {}).get("failed_stage")}
        if native.get("availability") == "recorded":
            diagnostic = directory / "native-usage-recheck.json"
            if diagnostic.exists():
                current = read(diagnostic)
                require(current["run_id"] == status["run_id"] and all(
                    current["usage"]["total"][key] == native["total"][key]
                    for key in ("calls", "total_tokens", "known_tokens", "elapsed_ms", "rework_calls")
                ), "Diagnostic reread differs from original metering.")
                native = current["usage"]
                output["validation_diagnostic_source"] = "later_read_only_get_usage_on_same_job"
            fields = ("calls", "failed_calls", "call_errors", "validation_rejections", "rework_calls", "rework_tokens", "elapsed_ms", "total_tokens",
                      "input_tokens", "output_tokens", "cached_input_tokens", "reasoning_output_tokens", "missing_usage_calls", "issues")
            output["native"] = {"elapsed_ms": native["elapsed_ms"],
                                "total": {k: native["total"].get(k) for k in fields},
                                "roles": {r: {k: value.get(k) for k in fields} for r, value in native["roles"].items()}}
        source = directory / "coordinator-version.json"
        if arm != "direct" and source.exists():
            output["coordinator_source_sha256"] = read(source)["source_sha256"]
        if "native_outcome" in output and output["native_outcome"]["status"] == "blocked":
            output["problem"] = "native_workflow_blocked_before_common_acceptance"
            output["native_outcome"]["contract_checks"] = [
                {k: row.get(k) for k in ("name", "attempt", "status")}
                for row in status.get("result", {}).get("coordinator_run", {}).get("stages", [])]
        arms[arm] = output
    first, second = (arms[k] for k in fixed["order"])
    accepted = first["accepted"] and second["accepted"]
    speed = (first["elapsed_ms"] / second["elapsed_ms"]) if accepted else None
    saving = (1 - second["elapsed_ms"] / first["elapsed_ms"]) * 100 if accepted else None
    report = {"plan": fixed, "arms": {k:arms[k] for k in fixed["order"]},
              "speedup_direct_over_polyflow": round(speed, 4) if accepted else None,
              "elapsed_time_saved_percent": round(saving, 2) if accepted else None}
    if "retry-polyflow" in arms:
        follow = arms["retry-polyflow"]
        accepted = first["accepted"] and follow["accepted"]
        combined_ms = second["elapsed_ms"] + follow["elapsed_ms"]
        complete = all(type(x["total_tokens"]) is int for x in (second,follow))
        report["follow_up_after_coordinator_repair"] = {
            "polyflow": follow,
            "successful_attempt_speedup_direct_over_polyflow": round(first["elapsed_ms"] / follow["elapsed_ms"], 4) if accepted else None,
            "successful_attempt_elapsed_time_saved_percent": round((1 - follow["elapsed_ms"] / first["elapsed_ms"]) * 100, 2) if accepted else None,
            "polyflow_active_ms_across_both_attempts": combined_ms,
            "polyflow_total_tokens_across_both_attempts": second["total_tokens"] + follow["total_tokens"] if complete else None,
            "polyflow_known_tokens_across_both_attempts": second["known_tokens"] + follow["known_tokens"],
            "active_time_speedup_direct_over_both_attempts": round(first["elapsed_ms"] / combined_ms, 4) if accepted else None,
        }
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("prepare","direct","polyflow","retry-polyflow","report"))
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    root = args.output.expanduser().resolve()
    if args.stage == "prepare":
        prepare(root)
    elif args.stage == "report":
        print(json.dumps(public_report(root), ensure_ascii=False, indent=2))
    else:
        run(root, args.stage)


if __name__ == "__main__":
    main()
