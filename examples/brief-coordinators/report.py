"""Build a public comparison from all six frozen jobs and their terminal receipts."""
import argparse
import hashlib
import json
import os
from pathlib import Path
from statistics import median
import subprocess
import tempfile
from xml.etree import ElementTree


HERE = Path(__file__).resolve().parent
STRATEGIES = ("classic-v1", "extract-check-v1")
ROLES = ("coordinator", "developer", "tester", "reviewer")


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def measured_median(values):
    values = list(values)
    return median(values) if values and None not in values else None


def exact_sum(values):
    values = list(values)
    return sum(values) if None not in values else None


def rate(rows, key):
    count = sum(row[key] for row in rows)
    return {"passed": count, "assigned": len(rows), "percent": round(100 * count / len(rows), 1)}


def strategy_summary(rows):
    accepted = [r for r in rows if r["final_pass"]]
    roles = {}
    for name in ROLES:
        invoked = [row["roles"][name] for row in rows if row["roles"][name]["calls"]]
        roles[name] = {
            "jobs_reaching_role": len(invoked),
            "median_ms_all_assigned": measured_median(row["roles"][name]["elapsed_ms"] for row in rows),
            "median_ms_when_called": measured_median(role["elapsed_ms"] for role in invoked),
        }
    return {
        "first_candidate_acceptance": rate(rows, "first_candidate_pass"),
        "zero_rework_acceptance": rate(rows, "zero_rework_pass"),
        "final_acceptance": rate(rows, "final_pass"),
        "jobs_reaching_review": sum(r["roles"]["reviewer"]["calls"] > 0 for r in rows),
        "model_calls": sum(row["calls"] for row in rows),
        "rework_calls": sum(row["rework_calls"] for row in rows),
        "rework_tokens": exact_sum(row["rework_tokens"] for row in rows),
        "known_rework_tokens": sum(row["known_rework_tokens"] for row in rows),
        "missing_rework_receipts": sum(row["missing_rework_receipts"] for row in rows),
        "median_rework_tokens_per_job": measured_median(row["rework_tokens"] for row in rows),
        "total_role_tokens": exact_sum(row["total_role_tokens"] for row in rows),
        "known_role_tokens": sum(row["known_role_tokens"] for row in rows),
        "native_job_ms_median_all": measured_median(row["native_job_ms"] for row in rows),
        "native_job_ms_median_accepted": measured_median(row["native_job_ms"] for row in accepted),
        "through_gate_ms_median_all": measured_median(row["through_gate_ms"] for row in rows),
        "through_gate_ms_median_accepted": measured_median(row["through_gate_ms"] for row in accepted),
        "role_time": roles,
    }


def compare_pairs(rows, case_ids):
    by_case = {(r["case"], r["strategy"]): r for r in rows}
    require(len(rows) == len(by_case) == 2 * len(case_ids)
            and set(by_case) == {(case, s) for case in case_ids for s in STRATEGIES},
            "Expected exactly one result for each planned case and strategy.")
    deltas = []
    for case in case_ids:
        classic, two_stage = [by_case[case, s] for s in STRATEGIES]
        passed = classic["final_pass"] and two_stage["final_pass"]
        def delta(key):
            a, b = classic[key], two_stage[key]
            return b - a if a is not None and b is not None else None
        deltas.append({
            "case": case,
            "both_accepted": passed,
            "native_job_ms_two_stage_minus_classic": delta("native_job_ms") if passed else None,
            "through_gate_ms_two_stage_minus_classic": delta("through_gate_ms") if passed else None,
            "rework_tokens_two_stage_minus_classic": delta("rework_tokens"),
        })
    both = [row for row in deltas if row["both_accepted"]]
    return {
        "both_accepted_pairs": len(both),
        "cases": deltas,
        "median_paired_native_job_delta_ms": measured_median(row["native_job_ms_two_stage_minus_classic"] for row in both),
        "median_paired_through_gate_delta_ms": measured_median(row["through_gate_ms_two_stage_minus_classic"] for row in both),
    }


def verify_meter(usage, model_calls, expected_model):
    """Recompute totals from individual calls, including partial and absent usage."""
    require(usage["availability"] == "recorded", "This experiment needs instrumented jobs.")
    ops = usage["operations"]
    if model_calls is not None:
        require(len(ops) == len(model_calls), "Different numbers of metered calls and model records.")
    receipt_count = 0
    for op, call in zip(ops, model_calls or []):
        require(op["role"] in ROLES and op["role"] == call["role"] and call["backend"] == "codex"
                and call["requested_model"] == expected_model, "Job dispatched to a different model or role.")
        receipt = call.get("receipt")
        if receipt is not None:
            require(receipt["backend"] == "codex" and receipt["role"] == op["role"]
                    and receipt["model"] == expected_model and receipt["model_source"] == "thread/start.model"
                    and receipt["turn_id"] == receipt["response_id"] and receipt["thread_id"]
                    and receipt["environment_access"] is False and receipt["reachable_mcp_services"] == 0,
                    "Model identity or role isolation receipt differs from the design.")
            require(receipt.get("usage") == op.get("usage"), "Call meter differs from provider token receipt.")
            receipt_count += 1

    def recheck(group, rows):
        complete = [op for op in rows if op["usage"] is not None and op["usage"].get("complete", True)]
        known = sum(op["usage"]["total_tokens"] for op in rows if op["usage"] is not None)
        require(group["calls"] == len(rows) and group["known_tokens"] == known
                and group["missing_usage_calls"] == len(rows) - len(complete)
                and group["total_tokens"] == (known if len(complete) == len(rows) else None)
                and group["elapsed_ms"] == exact_sum(op["elapsed_ms"] for op in rows),
                "Job or role totals disagree with individual operations.")
        rework = [op for op in rows if op["rework"]]
        missing = sum(op["usage"] is None or not op["usage"].get("complete", True) for op in rework)
        known_rework = sum(op["usage"]["total_tokens"] for op in rework if op["usage"] is not None)
        require(group["rework_calls"] == len(rework) and group["rework_known_tokens"] == known_rework
                and group["rework_tokens"] == (known_rework if missing == 0 else None),
                "Rework totals disagree with tagged operations.")
        return missing

    missing_rework = recheck(usage["total"], ops)
    require(set(usage["roles"]) == set(ROLES), "Role coverage differs.")
    for role in ROLES:
        recheck(usage["roles"][role], [op for op in ops if op["role"] == role])
    return receipt_count, missing_rework


def junit_cases(folder, gradle):
    cases = []
    for filename in gradle["xml_files"]:
        require(Path(filename).name == filename, "Invalid JUnit filename.")
        for item in ElementTree.parse(folder / filename).iter("testcase"):
            status = "passed"
            if any(item.find(tag) is not None for tag in ("error", "failure")):
                status = "failed"
            elif item.find("skipped") is not None:
                status = "skipped"
            cases.append((item.attrib["classname"], item.attrib["name"], status))
    require(sorted(cases) == sorted((c["class_name"], c["method_name"], c["status"]) for c in gradle["cases"]),
            "Gradle case list differs from source JUnit XML.")
    return cases


def feature_methods(case):
    return {"example.favorites." + Path(case["holdout_file"]).stem + "." + name for name in case["methods"]}


def gate_methods(case):
    return feature_methods(case) | {"example.favorites." + cls + ".homeStillShowsOriginalContent"
                                    for cls in ("HomeRegressionTest", "SealedHomeRegressionTest")}


def verify_baseline(root, plan):
    folder = root / "baseline"
    control = load(folder / "result.json")
    gradle = load(folder / "gradle/gradle.json")
    cases = junit_cases(folder / "gradle", gradle)
    actual = {cls + "." + name: status for cls, name, status in cases}
    suites = {key: {name: actual[name] for name in sorted(feature_methods(case))} for key, case in plan["cases"].items()}
    require(control["verified"] and control["tree"] == plan["tree"] and gradle["status"] == "tests_failed"
            and gradle["exit_code"] != 0 and {"path": plan["gradle"]["gradle_task"], "outcome": "FAILED"} in gradle["gradle_tasks"]
            and control["original_regression"] == actual["example.favorites.HomeRegressionTest.homeStillShowsOriginalContent"] == "passed"
            and len(cases) == len(actual) and gradle["skipped"] == 0 and "skipped" not in actual.values()
            and suites == control["suites"] and all("failed" in suite.values() for suite in suites.values()),
            "The baseline must pass the original regression and fail at least one named holdout for each request.")
    return {"original_regression": "passed", "cases": {key: {"executed": len(s), "failed": list(s.values()).count("failed")}
                                                       for key, s in suites.items()}}


def verify_positive_controls(root, plan):
    output = {}
    for name, case in plan["cases"].items():
        folder = root / "positive-controls" / name
        result = load(folder / "result.json")
        gradle = load(folder / "gradle/gradle.json")
        cases = junit_cases(folder / "gradle", gradle)
        require(result["status"] == gradle["status"] == "passed" and gradle["exit_code"] == 0
                and {"path": plan["gradle"]["gradle_task"], "outcome": "EXECUTED"} in gradle["gradle_tasks"]
                and result["failures"] == gradle["failures"] == result["skipped"] == gradle["skipped"] == 0
                and result["executed"] == gradle["executed"] == len(cases)
                and all(status == "passed" for _, _, status in cases)
                and gate_methods(case) <= {cls + "." + method for cls, method, _ in cases},
                "Reference patch did not execute and pass the sealed suite and original regressions.")
        output[name] = {k: result[k] for k in ("status", "executed", "failures", "skipped",
                                               "candidate_tree", "reference_patch_sha256")}
    return output


def reviewed_tree(repo, base, patch):
    """Derive the tree using a temporary index and object store, without touching the checkout."""
    with tempfile.TemporaryDirectory() as directory:
        scratch = Path(directory)
        objects = scratch / "objects"
        objects.mkdir()
        env = {**os.environ, "GIT_INDEX_FILE": str(scratch / "index"), "GIT_OBJECT_DIRECTORY": str(objects),
               "GIT_ALTERNATE_OBJECT_DIRECTORIES": str(repo.resolve() / ".git/objects")}
        def git(*args, data=None):
            return subprocess.run(["git", *args], cwd=repo, input=data, check=True, capture_output=True, env=env).stdout
        git("read-tree", base)
        git("apply", "--cached", "-", data=patch.read_bytes())
        return git("write-tree").decode().strip()


def verify_gate(folder, case, gate, task):
    """Read JUnit cases independently of the runner's saved verdict."""
    if gate["status"] == "not_run":
        require(not (folder / "gradle/gradle.json").exists(), "An unreported Gradle run exists.")
        return False, {"status": "not_run"}
    gradle = load(folder / "gradle/gradle.json")
    cases = junit_cases(folder / "gradle", gradle)
    failures = sum(c[2] == "failed" for c in cases)
    skipped = sum(c[2] == "skipped" for c in cases)
    expected = gate_methods(case)
    passed_names = {cls + "." + name for cls, name, status in cases if status == "passed"}
    observed = sorted(expected & passed_names)
    missing = sorted(expected - passed_names)
    require(gradle["task"] == task and gate["status"] == gradle["status"]
            and gate["observed_methods"] == observed and gate["missing_methods"] == missing
            and gate["executed"] == gradle["executed"] == len(cases) - skipped
            and gate["failures"] == gradle["failures"] == failures and gate["skipped"] == gradle["skipped"] == skipped,
            "Sealed gate differs from JUnit evidence.")
    ok = (gradle["status"] == "passed" and gradle["exit_code"] == 0 and not (failures or skipped or missing)
          and {"path": task, "outcome": "EXECUTED"} in gradle["gradle_tasks"])
    return ok, {"status": gate["status"], "tests_executed": gate["executed"], "failures": failures,
                "skipped": skipped, "required_methods": len(expected), "required_passed": len(observed),
                "candidate_tree": gate["candidate_tree"]}


def native_evidence(job, plan):
    folder = job / "artifacts/android"
    native = {"tests": None, "review_approved": None}
    if not (folder / "gradle-evidence.json").is_file():
        return native
    evidence = load(folder / "gradle-evidence.json")
    require(evidence["base_commit"] == plan["base"] and len(evidence["tasks"]) == 1
            and evidence["tasks"][0]["task"] == plan["gradle"]["gradle_task"] and evidence["checks"]["require_red"],
            "Unexpected native Gradle evidence.")
    tests = {"passed": evidence["checks"]["passed"]}
    for phase in ("baseline", "candidate"):
        execution = evidence["tasks"][0][phase]
        result_dir = folder / execution["artifact_dir"]
        cases = junit_cases(result_dir, execution)
        require(all(digest(result_dir / name) == h for name, h in execution["xml_sha256"].items()),
                "Original native JUnit XML changed.")
        tests[phase] = {"executed": sum(s != "skipped" for _, _, s in cases),
                        "failures": sum(s == "failed" for _, _, s in cases), "status": execution["status"]}
    native["tests"] = tests
    review = folder / "review.json"
    if review.is_file():
        decision = load(review)
        native_report = load(folder / "report.json")
        require(decision["evidence_id"] == native_report["evidence_id"]
                and decision["change_id"] == evidence["change_id"] == native_report["change_id"],
                "Native review does not match the tested candidate.")
        native["review_approved"] = decision["approved"]
    return native


def verify_arm(root, plan, arm):
    folder = root / "arms" / arm["key"]
    case = plan["cases"][arm["case"]]
    status = load(folder / "status.json")
    detail = load(folder / "usage.json")
    result = load(folder / "result.json")
    run_id = load(folder / "dispatch.json")["run_id"]
    job = root / "flow/state/jobs" / run_id
    request = load(job / "request.json")
    usage = detail["usage"]
    report = status.get("result", {})
    worker_failed = status["state"] == "failed" and not report.get("model_calls")
    require(run_id == result["run_id"] == detail["run_id"] == status["run_id"]
            and result["case"] == arm["case"] and result["strategy"] == arm["strategy"]
            and status["coordinator_strategy"] == request["config"]["coordinator_strategy"] == arm["strategy"]
            and request["config"]["roles"] == plan["roles"] and request["config"]["require_red"] is True
            and request["title"] == case["title"] and (worker_failed or report.get("base_commit") == plan["base"]),
            "Ticket, title, baseline or frozen role policy mismatch.")
    require(status["state"] == detail["state"] and status["state"] in {"finished", "failed"}
            and {k: v for k, v in usage.items() if k != "operations"} == status["usage"]
            and result["native_elapsed_ms"] == usage["elapsed_ms"]
            and result["through_gate_ms"] >= result["observed_native_ms"] >= 0, "MCP usage or duration mismatch.")
    receipt_count, missing_rework = verify_meter(usage, None if worker_failed else report["model_calls"], plan["model"])
    total = usage["total"]
    native_pass = (status["state"] == "finished" and report.get("status") == "passed"
                   and report.get("evidence_passed") is True and report.get("review_passed") is True)
    gate = result["gate"]
    require(native_pass == result["native_accepted"] == gate["review_approved"]
            and native_pass == (gate["status"] != "not_run"), "Native acceptance mismatch.")
    if native_pass:
        review = status["delivery"]["review"]
        tasks = status["delivery"]["actual_tests"]["gradle_tasks"]
        patch = job / "artifacts/change.patch"
        require(review["approved"] and review["standards_met"] and review["change_id"] == report["change_id"]
                and review["evidence_id"] == report["evidence_id"] and report["patch_sha256"] == digest(patch)
                and gate["candidate_tree"] == reviewed_tree(root / "flow/project", plan["base"], patch)
                and any(t["task"] == plan["gradle"]["gradle_task"] and t["new_test_failed_on_baseline"]
                        and t["requested_tests_passed"] and t["baseline"] == "tests_failed"
                        and t["candidate"] == "passed" and t["passed"] for t in tasks),
                "Candidate, native red/green tests or review identity mismatch.")
    gate_pass, gate_summary = verify_gate(folder, case, gate, plan["gradle"]["gradle_task"])
    accepted = native_pass and gate_pass
    candidate_first = accepted and all(op["rework"] != "review_rework" for op in usage["operations"])
    strict_first = accepted and total["rework_calls"] == 0
    require(result["common_passed"] == result["final_pass"] == accepted and result["first_pass"] == strict_first
            and result["first_candidate_pass"] == candidate_first, "Acceptance flags disagree with source evidence.")
    return {
        "case": arm["case"], "strategy": arm["strategy"], "run_id": run_id, "native_status": result["native_status"],
        "problem": detail["problem"], "first_candidate_pass": candidate_first, "zero_rework_pass": strict_first,
        "final_pass": accepted, "native": native_evidence(job, plan), "gate": gate_summary,
        "reviewed_patch_sha256": report.get("patch_sha256") if native_pass else None,
        "calls": total["calls"], "model_receipts": receipt_count,
        "rework_calls": total["rework_calls"], "rework_tokens": total["rework_tokens"],
        "known_rework_tokens": total["rework_known_tokens"], "missing_rework_receipts": missing_rework,
        "total_role_tokens": total["total_tokens"], "known_role_tokens": total["known_tokens"],
        "missing_usage_calls": total["missing_usage_calls"], "native_job_ms": usage["elapsed_ms"],
        "through_gate_ms": result["through_gate_ms"], "issues": total["issues"],
        "roles": {role: {k: usage["roles"][role][k] for k in ("calls", "elapsed_ms", "rework_calls", "total_tokens")}
                  for role in ROLES},
    }


def build(root):
    plan = load(root / "plan.json")
    require(plan["format"] == "brief-coordinators-v1" and plan["require_red"] is True
            and plan["roles"] == {r: {"backend": "codex", "model": plan["model"]} for r in ROLES},
            "Unexpected run plan.")
    require(len(plan["cases"]) == 3 and set(plan["cases"]) == {"favorites", "count", "unknown"},
            "Missing or unexpected requirement.")
    for case in plan["cases"].values():
        require(digest(HERE / case["holdout_file"]) == case["holdout_sha256"]
                and hashlib.sha256(case["title"].encode()).hexdigest() == case["title_sha256"],
                "Holdout source or request text changed.")
    rows = [verify_arm(root, plan, arm) for arm in plan["order"]]
    require(len({row["run_id"] for row in rows}) == len(rows), "Duplicate run ID.")
    pairs = compare_pairs(rows, list(plan["cases"]))
    return {
        "format": "brief-coordinators-public-v1", "base": plan["base"], "tree": plan["tree"],
        "roles": plan["roles"], "require_red": plan["require_red"], "gradle": plan["gradle"],
        "quality_sha256": plan["quality_sha256"], "standards_sha256": plan["standards_sha256"],
        "instructions_sha256": plan["instructions_sha256"],
        "coordinator_implementation_sha256": plan["coordinator_implementation_sha256"],
        "cases": {k: {field: c[field] for field in ("title", "title_sha256", "holdout_file", "holdout_sha256", "methods")}
                  for k, c in plan["cases"].items()},
        "baseline_controls": verify_baseline(root, plan), "positive_controls": verify_positive_controls(root, plan),
        "runs_in_order": rows, "strategies": {s: strategy_summary([r for r in rows if r["strategy"] == s])
                                              for s in STRATEGIES}, "paired": pairs,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="Experiment directory created by study.py.")
    parser.add_argument("--check", type=Path, help="Compare the reconstructed report to a public result file.")
    args = parser.parse_args()
    result = build(args.output)
    if args.check:
        require(result == load(args.check), "Published comparison differs from reconstructed receipts.")
        print("Verified all six jobs against the public comparison.")
    else:
        print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
