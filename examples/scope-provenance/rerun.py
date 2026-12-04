"""Repeat the three published extract-check jobs after the scope change, once per request."""
import argparse
import base64
import json
from pathlib import Path
import sys
import tempfile
from xml.etree import ElementTree

HERE = Path(__file__).resolve().parent
BRIEF = HERE.parent / "brief-coordinators"
sys.path.insert(0, str(BRIEF))
import study
import report as metrics

HISTORY = BRIEF / "observed.json"
PREVIOUS_PATCH = HERE / "before-count.patch"
PROBE = HERE / "CountNavigationProbe.java"


def verify_revision(plan, revision):
    repo = study.ROOT
    rev = study.fixture.text_git(repo, "rev-parse", "--verify", revision + "^{commit}")
    study.check(rev == revision, "Store a full, immutable runtime commit.")
    paths = study.fixture.text_git(repo, "ls-tree", "-r", "--name-only", rev).splitlines()
    runtime = sorted(p for p in paths if p.endswith(".py") and ("/" not in p or p.startswith("adapters/")))

    def blob_digest(path):
        return study.sha(study.git(repo, "show", rev + ":" + path).stdout)

    fingerprint = study.sha(b"\n".join((p + " " + blob_digest(p)).encode() for p in runtime))
    study.check(fingerprint == plan["runtime_sha256"]
                and blob_digest("standards.md") == plan["standards_sha256"]
                and blob_digest("coordinator_strategy.py") == plan["coordinator_implementation_sha256"]
                and {r: blob_digest("private-roles/" + r + ".md") for r in study.ROLES} == plan["instructions_sha256"],
                "The runtime commit does not match the frozen worker and role fingerprints.")


def verify_frozen(root, plan):
    revision = study.read(root / "revision.json")["runtime_revision"]
    verify_revision(plan, revision)
    old = study.read(HISTORY)
    study.check(plan["history_sha256"] == metrics.digest(HISTORY) and plan["probe_sha256"] == metrics.digest(PROBE)
                and all(plan[k] == old[k] for k in ("tree", "roles", "cases", "gradle", "require_red", "quality_sha256", "standards_sha256")),
                "The historical control or probe changed.")
    for case in plan["cases"].values():
        study.read_holdout(case)
    study.check_baseline(root / "flow/project", plan)
    return revision


def matched_plan(flow, base, tree):
    original = study.read(HISTORY)
    plan = study.frozen_plan(flow, base, tree)
    for key in ("tree", "roles", "cases", "gradle", "require_red", "quality_sha256", "standards_sha256"):
        study.check(plan[key] == original[key], f"Historical control changed: {key}")
    plan["order"] = [arm for arm in plan["order"] if arm["strategy"] == study.EXTRACT]
    plan["timing"] = "Historical comparator; three new sequential jobs. Native and through-gate times include terminal failures. Probe runs separately."
    runtime = sorted([*study.ROOT.glob("*.py"), *(study.ROOT / "adapters").rglob("*.py")])
    plan["runtime_sha256"] = study.sha(b"\n".join(
        (str(path.relative_to(study.ROOT)) + " " + metrics.digest(path)).encode() for path in runtime))
    plan["history_sha256"] = metrics.digest(HISTORY)
    plan["probe_sha256"] = metrics.digest(PROBE)
    return plan


def prepare(root):
    study.check(not root.exists() or not any(root.iterdir()), "Use a new, empty directory.")
    flow = root / "flow"
    ready = study.fixture.prepare(flow, study.EXTRACT)
    plan = matched_plan(flow, ready["base"], ready["tree"])
    study.fixture.rpc(flow, "set_roles", {"roles": plan["roles"]})
    revision = study.fixture.text_git(study.ROOT, "rev-parse", "HEAD^{commit}")
    verify_revision(plan, revision)
    study.save(root / "plan.json", plan)
    study.save(root / "revision.json", {"runtime_revision": revision})
    print("Frozen", plan["tree"], plan["model"], plan["order"], flush=True)


def artifacts(root, case):
    arm = root / "arms" / (case + "-" + study.EXTRACT)
    return root / "flow/state/jobs" / study.read(arm / "dispatch.json")["run_id"] / "artifacts"


def production_patch(root):
    directory = artifacts(root, "count") / "android"
    patch = directory / "production.patch"
    if not patch.is_file():
        study.check(not (directory / "change.patch").exists(), "Production partition of a candidate is missing.")
        return None
    data = study.read(directory / "report.json")
    study.check(data["base_commit"] == study.read(root / "plan.json")["base"]
                and data["patch_sha256"] == metrics.digest(directory / "change.patch"),
                "Count candidate does not match its native report.")
    repo = root / "flow/project"
    # The committed production partition plus test partition must reconstruct the native candidate tree.
    with tempfile.TemporaryDirectory() as scratch:
        both = Path(scratch) / "both.patch"
        both.write_bytes(patch.read_bytes() + (directory / "tests.patch").read_bytes())
        study.check(metrics.reviewed_tree(repo, data["base_commit"], both)
                    == metrics.reviewed_tree(repo, data["base_commit"], directory / "change.patch"),
                    "The saved production and test patches differ from the actual candidate.")
    return patch


def probe_inputs(root):
    new_patch = production_patch(root)
    return (("baseline", None), ("before", PREVIOUS_PATCH), ("after", new_patch))


def observe_tabs(root, plan, run):
    repo = root / "flow/project"
    results = {}
    for label, patch in probe_inputs(root):
        if label == "after" and patch is None:
            results[label] = {"status": "no_captured_candidate"}
            continue
        folder = root / "probes" / label
        tree = metrics.reviewed_tree(repo, plan["base"], patch) if patch else plan["tree"]
        identity = {"production_tree": tree, "probe_sha256": metrics.digest(PROBE)}
        if run:
            with tempfile.TemporaryDirectory() as scratch:
                checkout = Path(scratch) / "project"
                study.checkout_clean_baseline(repo, plan, checkout)
                if patch:
                    study.git(checkout, "apply", "--index", "-", data=patch.read_bytes())
                study.check(study.fixture.text_git(checkout, "write-tree") == tree, "Probe tree mismatch.")
                target = checkout / study.TEST_DIR / PROBE.name
                study.check(not target.exists(), "Probe source collides with a candidate class.")
                target.write_bytes(PROBE.read_bytes())
                study.run_gradle(checkout, plan["gradle"], folder)
                study.save(folder / "identity.json", identity)
        study.check(study.read(folder / "identity.json") == identity, "Probe inputs changed.")
        gradle = study.read(folder / "gradle.json")
        cases = metrics.junit_cases(folder, gradle)
        observed = {}
        for filename in gradle["xml_files"]:
            suite = ElementTree.parse(folder / filename)
            if suite.getroot().get("name") != "example.favorites.CountNavigationProbe":
                continue
            for line in (suite.findtext("system-out") or "").splitlines():
                if line.startswith("observed-tabs/"):
                    _, sample, values = line.split("/", 2)
                    study.check(sample not in observed, "Duplicate probe sample.")
                    observed[sample] = [base64.b64decode(v, validate=True).decode() for v in values.split(",")] if values else []
        probe_cases = {method: status for cls, method, status in cases if cls == "example.favorites.CountNavigationProbe"}
        expected = {sample + "SavedTitles": "passed" if tabs == ["首页"] else "failed" for sample, tabs in observed.items()}
        task_outcomes = [t["outcome"] for t in gradle["gradle_tasks"] if t["path"] == plan["gradle"]["gradle_task"]]
        if label != "after":
            failed = sum(status == "failed" for status in expected.values())
            study.check(set(observed) == {"empty", "populated"} and gradle["skipped"] == 0
                        and probe_cases == expected and len(cases) == 3 and gradle["failures"] == failed
                        and gradle["status"] == ("tests_failed" if failed else "passed")
                        and ("FAILED" if failed else "EXECUTED") in task_outcomes,
                        "Historical control cases or their Gradle outcome disagree with the observed tabs.")
        for case_name, status in expected.items():
            study.check(probe_cases.get(case_name) == status and bool(set(task_outcomes) & {"EXECUTED", "FAILED"}),
                        "Published tab output must agree with its actual JUnit assertion.")
        complete = set(observed) == {"empty", "populated"}
        results[label] = {**identity, "status": "observed" if complete else "incomplete",
                          "tabs": observed, "probe_cases": probe_cases, "gradle_status": gradle["status"],
                          "original_regression": next((status for cls, name, status in cases
                              if cls + "." + name == study.ORIGINAL_METHOD), None),
                          "production_patch_sha256": metrics.digest(patch) if patch else None}
    for label, tabs in (("baseline", ["首页"]), ("before", ["首页", "收藏"])):
        study.check(results[label]["tabs"] == {"empty": tabs, "populated": tabs},
                    f"The control no longer demonstrates the historical {label} behavior.")
    return results


def source_audit(root, case):
    folder = artifacts(root, case)
    contract_path = folder / "contract.json"
    if not contract_path.is_file():
        return {"contract_recorded": False}
    sources = {s["id"]: (doc["name"], s["text"]) for doc in study.read(folder / "sources.json") for s in doc["segments"]}
    clauses = study.read(contract_path)["acceptance"]
    for row in clauses:
        evidence = row["evidence"]
        study.check(evidence and all(e["quote"].strip() and e["document"] == sources[e["ref"]][0]
                    and e["quote"] in sources[e["ref"]][1] for e in evidence)
                    and row["check"] == "\n".join(e["quote"] for e in evidence)
                    and row["refs"] == list(dict.fromkeys(e["ref"] for e in evidence)),
                    "An acceptance claim lacks its original request quotation.")
    result = {"contract_recorded": True, "verified_clauses": len(clauses)}
    if case == "count":
        # Synthetic public task, limited to the actual evidence, candidate paths, and observed test identifiers.
        result["clauses"] = [{k: c[k] for k in ("id", "evidence", "verification", "verification_hint")} for c in clauses]
        candidate = folder / "android"
        native = study.read(candidate / "report.json") if (candidate / "report.json").exists() else {}
        for key in ("changed_production", "changed_tests"):
            result[key] = native.get(key)
        if (folder / "review.json").is_file():
            decision = study.read(folder / "review.json")
            result["review"] = {"approved": decision["approved"], "reason": decision["reason"]}
        grade_dir = candidate / "gradle/01/candidate"
        if (grade_dir / "gradle.json").is_file():
            cases = metrics.junit_cases(grade_dir, study.read(grade_dir / "gradle.json"))
            result["native_candidate_tests"] = [{"class": cls, "method": name, "status": status} for cls, name, status in cases]
    return result


def report(root, plan, previous, revision):
    original = study.read(HISTORY)
    before = [r for r in original["runs_in_order"] if r["strategy"] == study.EXTRACT]
    if previous:
        prior_plan = study.read(previous / "plan.json")
        verified = [metrics.verify_arm(previous, prior_plan, arm) for arm in prior_plan["order"] if arm["strategy"] == study.EXTRACT]
        study.check(verified == before and production_patch(previous).read_bytes() == PREVIOUS_PATCH.read_bytes(),
                    "Published baseline differs from the historical receipts or saved count patch.")
    after = [metrics.verify_arm(root, plan, arm) for arm in plan["order"]]
    study.check([row["case"] for row in before] == [row["case"] for row in after]
                and len({row["run_id"] for row in before + after}) == 6, "Expected three distinct matched pairs.")
    return {"format": "scope-provenance-v1", "comparison": "extract-check-v1 before/after",
            "runtime_revision": revision, "history_sha256": plan["history_sha256"], "runtime_sha256": plan["runtime_sha256"],
            "tree": plan["tree"], "base": plan["base"], "roles": plan["roles"],
            "cases": plan["cases"], "quality_sha256": plan["quality_sha256"], "standards_sha256": plan["standards_sha256"],
            "instructions_sha256": plan["instructions_sha256"], "coordinator_implementation_sha256": plan["coordinator_implementation_sha256"],
            "before": metrics.strategy_summary(before), "after": metrics.strategy_summary(after),
            "historical_jobs": {r["case"]: r["run_id"] for r in before}, "new_jobs": after,
            "source_audit": {r["case"]: source_audit(root, r["case"]) for r in after},
            "count_navigation": observe_tabs(root, plan, False)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("prepare", "run", "probe", "report"))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--previous", type=Path, help="Optional original six-ticket directory for independent receipt validation.")
    parser.add_argument("--check", type=Path, help="Compare the rebuilt report to a saved public JSON file.")
    args = parser.parse_args()
    root = args.output.resolve()
    if args.command == "prepare":
        prepare(root)
        return
    plan = study.read(root / "plan.json")
    revision = verify_frozen(root, plan)
    if args.command == "run":
        for arm in plan["order"]:
            study.check(plan == matched_plan(root / "flow", plan["base"], plan["tree"]), "Runtime changed before dispatch.")
            study.run_one(root, plan, arm)
    elif args.command == "probe":
        print(json.dumps(observe_tabs(root, plan, True), ensure_ascii=False, indent=2))
    else:
        data = report(root, plan, args.previous.resolve() if args.previous else None, revision)
        if args.check:
            study.check(data == study.read(args.check), "Comparison does not match the original receipts.")
            if args.check.resolve() == HERE / "observed.json":
                recorded = data["count_navigation"]["after"].get("production_patch_sha256")
                archived = HERE / "after-count.patch"
                study.check((metrics.digest(archived) if archived.exists() else None) == recorded,
                            "Published count diff differs from the probed production candidate.")
            print("Three paired jobs, acceptance sources, Gradle results, and count navigation verified.")
        else:
            print(json.dumps(data, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
