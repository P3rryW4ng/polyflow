"""Run frozen acceptance checks and swap independently generated tests in the sandbox."""
import argparse
from collections import Counter
from pathlib import Path
import tempfile

from live_plan import PROBE, engine
from common import blobs, materialize, read, save, sha, snapshot_digest
from project import inspect_project, run_checks
from task_graph import verify_delivery


def check_suite(repo, commit, tests, directory, *, misuse=None):
    paths = inspect_project(repo, commit)["production_files"]
    source = blobs(repo, commit, paths)
    if misuse is not None:
        # Deliberately consume no result. The display is right today but would
        # silently disagree if the shared label changed. Only touch the export.
        prefix = {"listing": "列表", "detail": "详情"}[misuse]
        body = ("from . import label\n\n"
                "def render(days):\n"
                "    label.render(days)\n"
                '    value = "今天发货" if days == 0 else f"{days} 天后发货"\n'
                f'    return "{prefix}｜" + value\n')
        source[f"src/dispatch/{misuse}.py"] = (body.encode(),False)
    if set(source) & set(tests):
        raise ValueError("Tests overlap production code")
    with tempfile.TemporaryDirectory(prefix="polyflow-swap-") as tmp:
        materialize(Path(tmp), {**source, **tests})
        result = run_checks(Path(tmp), "python-unittest", directory)
    groups = {}
    for case in result["cases"]:
        key = case["class_name"].split(".")[-1]
        groups.setdefault(key, Counter())[case["status"]] += 1
    if result["status"] == "error" or not result["executed"]:
        raise ValueError(f"Test runner failed. See {directory}")
    return dict(source_commit=commit, injected_fault=misuse, production_sha256=snapshot_digest(source),
                tests_sha256=snapshot_digest(tests), status=result["status"],
                executed=result["executed"], failures=result["failures"], skipped=result["skipped"],
                groups=groups, case_artifact_sha256=result["case_artifact_sha256"])


def replay(root, baseline_only):
    inputs = read(root/"inputs.json")
    repo = root/"project"
    if str(repo) != inputs["config"]["workspace"] or sha(PROBE.read_bytes()) != inputs["probe_sha256"]:
        raise ValueError("Workspace or frozen checks changed")
    commits = {"baseline": inputs["base"]}
    suites = {"frozen": {"tests/test_fixed.py": (PROBE.read_bytes(), False)}}
    if not baseline_only:
        for mode in ("serial", "parallel"):
            record = read(root/mode/"result.json")
            report = record["result"]
            if report["status"] != "dual_subtasks_passed":
                continue
            verify_delivery(root/"state/jobs"/record["run_id"], inputs["config"], report)
            commit = commits[mode] = report["final_commit"]
            paths = inspect_project(repo, commit)["test_files"]
            tests = blobs(repo, commit, paths)
            fixed = blobs(repo, inputs["base"], [engine.INTEGRATION_SOURCE])[engine.INTEGRATION_SOURCE]
            if sha(fixed[0]) != inputs["integration_sha256"] or engine.INTEGRATION_TARGET in tests:
                raise ValueError("Integration test mismatch")
            suites[mode] = {**tests, engine.INTEGRATION_TARGET: fixed}
    out = root/("preflight" if baseline_only else "replay")
    out.mkdir()
    matrix = {}
    for code, commit in commits.items():
        matrix[code] = {}
        for suite, files in suites.items():
            result = check_suite(repo, commit, files, out/code/suite)
            matrix[code][suite] = result
            print(code, suite, result["status"], result["executed"], result["failures"], result["groups"])
            save(out/"matrix.json", matrix)
    counts = matrix["baseline"]["frozen"]["groups"]
    if counts != {"Requirements": {"passed":1,"failed":5}, "Observations":{"passed":2}}:
        raise ValueError("The control did not expose the original bugs")
    if not baseline_only:
        for code in ("serial","parallel"):
            if code not in matrix:
                raise ValueError(f"{code} has no approved delivery")
            row = matrix[code]
            if row["frozen"]["groups"].get("Requirements") != {"passed":6}:
                raise ValueError(f"Missing or failing requirement on {code}")
            for suite in ("serial","parallel"):
                item = row[suite]
                if (item["status"] != "passed" or item["skipped"] or
                    item["executed"] != matrix[suite][suite]["executed"] or
                    item["tests_sha256"] != matrix[suite][suite]["tests_sha256"]):
                    raise ValueError(f"Cross-test failure on {code} with {suite}")
        # Optional diagnostic after the actual acceptance matrix. Never use
        # these synthetic faults to rewrite the original review or test count.
        if matrix["serial"]["frozen"]["production_sha256"] == matrix["parallel"]["frozen"]["production_sha256"]:
            faults = {}
            for page in ("listing", "detail"):
                faults[page] = {}
                for name, tests in suites.items():
                    item = check_suite(repo, commits["serial"], tests, out/("fault-"+page)/name, misuse=page)
                    faults[page][name] = item
                    print("ignored-return",page,name,item["status"],item["failures"])
            save(out/"diagnostics.json",faults)


if __name__ == "__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("root",type=Path)
    p.add_argument("--baseline-only",action="store_true")
    args=p.parse_args()
    replay(args.root.resolve(strict=True), args.baseline_only)
