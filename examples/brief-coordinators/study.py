"""Run six serial, matched Android jobs. Each request ID is used once per study."""
import argparse
from pathlib import Path
import re
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path[:0] = [str(ROOT), str(HERE.parent / "favorites-lifecycle"), str(ROOT / "adapters/android")]
import run as fixture
from common import git, materialize, read, save, sha
from gradle_runner import run_gradle

MODEL = "gpt-6.2-sol"
CLASSIC, EXTRACT = "classic-v1", "extract-check-v1"
TASK = {"gradle_task": ":app:testDebugUnitTest", "module_dir": "app", "gradle_version": "8.13"}
SOURCES = {
    "favorites": ("在「首页」后新增「收藏」Tab，点击后按原顺序逐条显示收藏标题，无收藏时列表为空，切回首页显示原内容。",
                  "../favorites-benchmark/HoldoutFavoritesTest.java"),
    "count": ("打开首页时，有收藏就在「首页内容」下一行显示「已收藏 N 项」，每项计一次；没有收藏时只显示原来的一行。",
              "HoldoutCountTest.java"),
    "unknown": ("首页收到不存在的 Tab 名称时返回空列表；打开「首页」仍只显示原有的「首页内容」。",
                "HoldoutUnknownTest.java"),
}
ROLES = ("coordinator", "developer", "tester", "reviewer")
TEST_DIR = Path("app/src/test/java/example/favorites")


def check(ok, message):
    if not ok:
        raise ValueError(message)


def frozen_plan(flow, base, tree):
    repo = flow / "project"
    cases = {}
    order = []
    for index, (key, (title, file)) in enumerate(SOURCES.items()):
        suite = (HERE / file).read_bytes()
        names = re.findall(rb"@Test\s+public void (\w+)\(", suite)
        check(names and len(names) == len(set(names)), "Each holdout needs uniquely named JUnit cases.")
        cases[key] = {"title": title, "title_sha256": sha(title.encode()), "holdout_file": file,
                      "holdout_sha256": sha(suite), "methods": [name.decode() for name in names]}
        for strategy in ((CLASSIC, EXTRACT) if index % 2 == 0 else (EXTRACT, CLASSIC)):
            order.append({"case": key, "strategy": strategy, "key": key + "-" + strategy})
    return {"format": "brief-coordinators-v1", "base": base, "tree": tree, "model": MODEL,
            "roles": {role: {"backend": "codex", "model": MODEL} for role in ROLES},
            "cases": cases, "order": order, "gradle": TASK, "require_red": True,
            "quality_sha256": sha(git(repo, "show", base + ":QUALITY.md").stdout),
            "standards_sha256": sha((ROOT / "standards.md").read_bytes()),
            "instructions_sha256": {r: sha((ROOT / "private-roles" / (r + ".md")).read_bytes()) for r in ROLES},
            "coordinator_implementation_sha256": sha((ROOT / "coordinator_strategy.py").read_bytes()),
            "acceptance": "Native author tests red on baseline, green on candidate and native reviewer approval; a fresh candidate must pass every named holdout and original regression with zero failures/skips.",
            "first_candidate_pass": "Accepted on this job with no candidate review_rework; pre-candidate coordinator retries are allowed. All dispatched jobs are in the denominator.",
            "first_pass": "Accepted on this job with no metered rework calls of any kind.",
            "timing": "Native elapsed_ms spans server acceptance through native terminal outcome. Common sealed Gradle gate is timed separately. Sequential AB/BA/AB, no write-back or repeated jobs."}


def prepare(root):
    check(not root.exists() or not any(root.iterdir()), "Choose an empty experiment directory.")
    root.mkdir(parents=True, exist_ok=True)
    flow = root / "flow"
    ready = fixture.prepare(flow, CLASSIC)
    plan = frozen_plan(flow, ready["base"], ready["tree"])
    fixture.rpc(flow, "set_roles", {"roles": plan["roles"]})
    check(fixture.rpc(flow, "get_roles", {})["roles"] == plan["roles"], "Could not bind the same role models.")
    save(root / "plan.json", plan)
    print("Frozen", plan["base"], plan["tree"], flush=True)


def check_baseline(repo, plan):
    check(fixture.text_git(repo, "rev-parse", "HEAD") == plan["base"]
          and fixture.text_git(repo, "rev-parse", "HEAD^{tree}") == plan["tree"]
          and not git(repo, "status", "--porcelain", "--untracked-files=all").stdout,
          "The shared workspace must remain at the original clean baseline.")


def checkout_clean_baseline(repo, plan, target):
    target.mkdir(parents=True)
    # Populate only committed objects, never a prior arm's working directory.
    git(repo, "clone", "--no-local", "-q", "--", str(repo), str(target))
    check_baseline(target, plan)


def read_holdout(case):
    path = HERE / case["holdout_file"]
    body = path.read_bytes()
    check(sha(body) == case["holdout_sha256"], "Holdout changed.")
    return str(TEST_DIR / path.name), body


def expected_methods(case):
    prefix = "example.favorites." + Path(case["holdout_file"]).stem + "."
    return {prefix + method for method in case["methods"]}


ORIGINAL_METHOD = "example.favorites.HomeRegressionTest.homeStillShowsOriginalContent"
SEALED_ORIGINAL_METHOD = "example.favorites.SealedHomeRegressionTest.homeStillShowsOriginalContent"


def baseline_controls(root, plan):
    """Prove each sealed suite detects a missing feature; run outside the timed arms."""
    folder = root / "baseline"
    gradle_output = folder / "gradle"
    if (gradle_output / "gradle.json").is_file():
        grade = read(gradle_output / "gradle.json")
    else:
        target = folder / "candidate"
        checkout_clean_baseline(root / "flow/project", plan, target)
        for case in plan["cases"].values():
            path, body = read_holdout(case)
            check(not (target / path).exists(), "Holdout class collision.")
            materialize(target, {path: (body, False)})
        grade = run_gradle(target, TASK, gradle_output)
    actual = {c["class_name"] + "." + c["method_name"]: c["status"] for c in grade["cases"]}
    suites = {key: {method: actual.get(method) for method in sorted(expected_methods(case))}
              for key, case in plan["cases"].items()}
    valid = (grade["status"] == "tests_failed" and grade["skipped"] == 0
             and actual.get(ORIGINAL_METHOD) == "passed"
             and all("failed" in suite.values() and set(suite.values()) <= {"passed", "failed"}
                     for suite in suites.values()))
    save(folder / "result.json", {"tree": plan["tree"], "verified": valid, "suites": suites,
                                  "original_regression": actual.get(ORIGINAL_METHOD)})
    check(valid, "The baseline must pass its original regression and fail each sealed suite.")
    print("Baseline controls verified", flush=True)


def common_gate(repo, case, plan, folder, patch):
    target = folder / "candidate"
    original_file = TEST_DIR / "HomeRegressionTest.java"
    source = git(repo, "show", plan["base"] + ":" + str(original_file)).stdout
    original_copy = source.replace(b"class HomeRegressionTest", b"class SealedHomeRegressionTest", 1)
    check(original_copy != source, "Original test fixture changed.")
    path, body = read_holdout(case)
    additions = {path: (body, False),
                 str(TEST_DIR / "SealedHomeRegressionTest.java"): (original_copy, False)}
    grade_path = folder / "gradle/gradle.json"
    if grade_path.is_file():
        with tempfile.TemporaryDirectory() as scratch:
            expected = Path(scratch) / "candidate"
            checkout_clean_baseline(repo, plan, expected)
            git(expected, "apply", "--index", "-", data=patch)
            expected_tree = fixture.text_git(expected, "write-tree")
        check(fixture.text_git(target, "rev-parse", "HEAD") == plan["base"]
              and fixture.text_git(target, "write-tree") == expected_tree
              and git(target, "diff", "--quiet", check=False).returncode == 0
              and all((target / key).read_bytes() == value[0] for key, value in additions.items()),
              "Completed common gate does not match the frozen inputs.")
        result = read(grade_path)
    else:
        if target.exists() or grade_path.parent.exists():
            preserved = Path(tempfile.mkdtemp(dir=folder, prefix="incomplete-gate-"))
            for item in (target, grade_path.parent):
                if item.exists():
                    item.rename(preserved / item.name)
        checkout_clean_baseline(repo, plan, target)
        git(target, "apply", "--index", "-", data=patch)
        check(all(not (target / p).exists() for p in additions), "Holdout class collision.")
        materialize(target, additions)
        result = run_gradle(target, TASK, folder / "gradle")
    tree = fixture.text_git(target, "write-tree")
    expected = expected_methods(case) | {ORIGINAL_METHOD, SEALED_ORIGINAL_METHOD}
    passed = {c["class_name"] + "." + c["method_name"] for c in result["cases"] if c["status"] == "passed"}
    return {**{k: result[k] for k in ("status", "executed", "failures", "skipped")},
            "observed_methods": sorted(expected & passed), "missing_methods": sorted(expected - passed),
            "candidate_tree": tree, "review_approved": True}


def elapsed_ms(start):
    return (time.monotonic_ns() - start) // 1_000_000


def dispatch_and_wait(flow, folder, args):
    folder.mkdir(parents=True, exist_ok=True)
    if not (folder / "start.json").exists():
        save(folder / "start.json", {"monotonic_ns": time.monotonic_ns(), "request": args})
    start = read(folder / "start.json")
    check(start["request"] == args, "Refusing mismatched resume.")
    started = start["monotonic_ns"]
    print("Dispatch", folder.name, flush=True)
    dispatch = fixture.rpc(flow, "start_job", args)
    run_id = dispatch["run_id"]
    if (folder / "dispatch.json").exists():
        check(read(folder / "dispatch.json")["run_id"] == run_id, "Duplicate ticket.")
    else:
        save(folder / "dispatch.json", {"run_id": run_id})
    while True:
        status = fixture.rpc(flow, "status", {"run_id": run_id, "wait_seconds": 15})
        if status["state"] != "running":
            break
    native_ms = elapsed_ms(started)
    save(folder / "status.json", status)
    detail = fixture.rpc(flow, "get_usage", {"run_id": run_id})
    save(folder / "usage.json", detail)
    return run_id, started, native_ms, status, detail


def run_one(root, plan, arm):
    flow = root / "flow"
    repo = flow / "project"
    folder = root / "arms" / arm["key"]
    if (folder / "result.json").is_file():
        return
    check_baseline(repo, plan)
    fixture.rpc(flow, "set_coordinator_strategy", {"strategy": arm["strategy"]})
    check(fixture.rpc(flow, "get_roles", {})["roles"] == plan["roles"], "Role binding drift.")
    case = plan["cases"][arm["case"]]
    args = {"request_id": "brief-coordinators-" + arm["key"], "title": case["title"], "files": []}
    run_id, started, native_ms, status, detail = dispatch_and_wait(flow, folder, args)
    stats = detail["usage"]
    check(status["run_id"] == detail["run_id"] == run_id and status["coordinator_strategy"] == arm["strategy"]
          and stats["availability"] == "recorded" and stats["total"]["calls"] == len(stats["operations"])
          and all(v == status["usage"][k] for k, v in stats.items() if k != "operations"),
          "Status, policy or usage did not match this ticket.")
    job = flow / "state/jobs" / run_id
    req = read(job / "request.json")
    check(req["config"]["roles"] == plan["roles"] and req["config"]["require_red"]
          and req["config"]["coordinator_strategy"] == arm["strategy"] and req["title"] == args["title"],
          "Worker received different inputs.")
    report = status.get("result", {})
    receipts = [{"role": item["role"], "model": item["receipt"]["model"]} for item in report.get("model_calls", [])
                if "receipt" in item]
    check(all(item["model"] == MODEL for item in receipts), "Unexpected executed model.")
    native_pass = (status["state"] == "finished" and report.get("status") == "passed"
                   and report.get("review_passed") is True and report.get("evidence_passed") is True)
    gate = {"status": "not_run", "observed_methods": [], "missing_methods": [], "review_approved": False}
    if native_pass:
        check({i["role"] for i in receipts} == set(ROLES), "Missing role receipts.")
        patch = (job / "artifacts/change.patch").read_bytes()
        check(sha(patch) == report["patch_sha256"] and report["base_commit"] == plan["base"]
              and status["delivery"]["review"]["approved"], "Delivery evidence differs.")
        gate = common_gate(repo, case, plan, folder, patch)
    accepted = (native_pass and gate["status"] == "passed" and not gate["missing_methods"]
                and gate["skipped"] == 0 and gate["failures"] == 0)
    total = stats["total"]
    rejected_candidate = any(op["rework"] == "review_rework" for op in stats["operations"])
    result = {
        **arm, "run_id": run_id,
        "native_status": report.get("status", status["state"]),
        "native_accepted": native_pass, "common_passed": accepted, "final_pass": accepted,
        "first_pass": accepted and total["rework_calls"] == 0,
        "first_candidate_pass": accepted and not rejected_candidate,
        "model_receipts": receipts, "gate": gate, "native_elapsed_ms": stats["elapsed_ms"],
        "observed_native_ms": native_ms, "through_gate_ms": elapsed_ms(started),
    }
    save(folder / "result.json", result)
    print("Finished", arm["key"], run_id, result["native_status"], gate["status"], flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["prepare", "run", "baseline"])
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    root = args.output.resolve()
    if args.action == "prepare":
        prepare(root)
        return
    plan = read(root / "plan.json")
    check(plan == frozen_plan(root / "flow", plan["base"], plan["tree"]), "Frozen inputs changed.")
    if args.action == "baseline":
        baseline_controls(root, plan)
        return
    for arm in plan["order"]:
        run_one(root, plan, arm)


if __name__ == "__main__":
    main()
