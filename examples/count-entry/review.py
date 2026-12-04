"""Review the committed patch together with its verified emulator and JVM results."""
import argparse
from datetime import datetime
import fcntl
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path[:0] = [str(ROOT), str(HERE.parent / "brief-coordinators"), str(HERE.parent / "mixed-tabs")]
from common import base_of, canonical, git, read, safe_path, save, sha
from provider_common import ModelCallError
from report import junit_cases, reviewed_tree
from review_device import receipt_ok
from rooms import Rooms
from workflow import check_review, review_schema, REVIEW_GUIDE


MODEL = "gpt-6.2-sol"
TASK = ":app:testDebugUnitTest"
TEST_SOURCE = HERE / "checks/HomeFavoritesCountTest.java"
BASE_COUNT = read(HERE.parent / "brief-coordinators/observed.json")["cases"]["count"]["title"]
EXPECTED_TESTS = {
    "example.favorites.HomeRegressionTest.homeStillShowsOriginalContent",
    *("example.favorites.HomeFavoritesCountTest." + name for name in (
        "showsOneFavoriteBelowHomeContent", "showsCountForTwoSavedItems",
        "countsAllThreeSavedItemsWhenTwoShareATitle", "showsOnlyOriginalHomeContentWhenNoItemsAreSaved")),
}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def contract(request):
    acceptance = []
    originals = {"chat": request, "original": BASE_COUNT}
    for ident, ref, quote, hint in [
        ("DATA", "chat", "收藏来自示例本地持久库，只接读写接口", "检查启动入口、应用私有收藏持久化读写及写后强停重启的观测。"),
        ("EMPTY", "original", "没有收藏时只显示原来的一行", "没有收藏时，真实首页仅显示原来的一行。"),
        ("COUNT", "original", "在「首页内容」下一行显示「已收藏 N 项」，每项计一次", "有收藏时，真实首页第二行显示条目数，同名收藏各计一次。"),
        ("TABS", "chat", "不加界面", "候选的真实首页仍然只有原来的首页导航按钮。"),
    ]:
        require(quote in originals[ref], "Review criterion lost its source quotation.")
        acceptance.append({"id": ident, "check": quote, "refs": [ref], "verification": "test",
                           "evidence": [{"ref": ref, "quote": quote}], "verification_hint": hint})
    return {"summary": request, "acceptance": acceptance, "questions": [], "terms": [], "bindings": []}


def gradle_evidence(root, commit, tree):
    folder = root / "jvm"
    identity = read(folder / "identity.json")
    gradle = read(folder / "gradle.json")
    cases = junit_cases(folder, gradle)
    require(identity["candidate"] == commit and identity["candidate_tree"] == tree
            and identity["test_source_sha256"] == sha(TEST_SOURCE.read_bytes())
            and identity["gradle_sha256"] == sha((folder / "gradle.json").read_bytes()),
            "JVM regression was produced for different source, tests or evidence.")
    require(gradle["status"] == "passed" and gradle["exit_code"] == gradle["skipped"] == gradle["failures"] == 0
            and {"path": TASK, "outcome": "EXECUTED"} in gradle["gradle_tasks"]
            and len(cases) == gradle["executed"] and all(status == "passed" for _, _, status in cases)
            and EXPECTED_TESTS <= {cls + "." + name for cls, name, _ in cases},
            "Candidate did not execute and pass the required Gradle tests.")
    return {"identity": identity, "task": TASK, "cases": sorted(cls + "." + name for cls, name, _ in cases),
            "junit_sha256": {name: sha((folder / name).read_bytes()) for name in gradle["xml_files"]}}


def check_device_pair(red, green):
    require(red["suite_sha256"] == green["suite_sha256"] and red["sdk"] == green["sdk"]
            and not red["passed"] and green["passed"]
            and datetime.fromisoformat(red["finished_at"]) <= datetime.fromisoformat(green["started_at"]),
            "The two device stages must run the same test in red then green order.")
    require(set(red["scenarios"]) == set(green["scenarios"]) == {"fresh", "empty", "saved"},
            "Missing launcher scenario.")
    for key in green["scenarios"]:
        before, after = red["scenarios"][key], green["scenarios"][key]
        require(before["seed_titles"] == after["seed_titles"] and before["tabs"] == after["tabs"] == ["首页"]
                and before["activity"] == after["activity"] and "MainActivity" in after["activity"],
                "Launcher, navigation or scene inputs changed between baseline and candidate.")
        require(before["visible_rows"] == ["首页内容", "已收藏 2 项"] and before["passed"] is False,
                "Baseline did not reproduce the fixed count at the real entry.")
        require(after["visible_rows"] == (["首页内容", "已收藏 3 项"] if key == "saved" else ["首页内容"])
                and after["passed"] is True, "Candidate launcher did not show the exact expected rows.")
    titles = green["scenarios"]["saved"]["seed_titles"]
    require(len(titles) == 3 and len(set(titles)) < 3, "Three saved entries must include a duplicate title.")


def developer_delivery(root, manifest, red, green, sources, changed_paths):
    mode = manifest["developer_mode"]
    if mode == "replay":
        require(not (root / "developer/model.json").exists(), "Live model response mislabeled as a replay.")
        return {"mode": "replay"}
    require(mode == "live", "Unknown developer delivery mode.")
    from develop import developer_materials
    folder = root / "developer"
    model = read(folder / "model.json")
    summary = read(folder / "summary.json")
    call, = model["calls"]
    receipt = call["receipt"]
    packet = developer_materials(root / "project", manifest["base"], red)
    require(receipt_ok(receipt, "developer", MODEL) and model["base"] == summary["base"] == manifest["base"]
            and sha(canonical(packet)) == model["input_sha256"] == summary["input_sha256"]
            and summary["red_apk_sha256"] == red["apk_sha256"] and summary["candidate_tree"] == green["tree"]
            and summary["usage"] == receipt.get("usage")
            and summary["patch_sha256"] == manifest["patch_sha256"] == sha((folder / "entry-fix.patch").read_bytes()),
            "Developer receipt or produced patch does not match the tested delivery.")
    times = (red["finished_at"], model["started"], model["finished"], green["started_at"])
    timeline = [datetime.fromisoformat(v) for v in times]
    require(timeline == sorted(timeline) and (summary["started"], summary["finished"]) == times[1:3],
            "Developer delivery must follow the red observations and precede candidate verification.")
    files = model["response"]["files"]
    require(sorted(item["path"] for item in files) == sorted(changed_paths)
            and all(sources[item["path"]] == item["content"] for item in files),
            "Candidate source differs from the developer's returned files.")
    failures = folder / "transport-failures.json"
    prior = read(failures) if failures.is_file() else []
    return {"mode": "live", "model": receipt["model"], "accepted_call_usage": receipt.get("usage"),
            "prior_transport_errors": [{"kind": f["kind"], "usage": f["usage"]} for f in prior],
            "input_sha256": model["input_sha256"], "red_apk_sha256": red["apk_sha256"],
            "started": model["started"], "finished": model["finished"],
            "thread_digest": sha(receipt["thread_id"].encode())}


def rework_evidence(root, manifest, green):
    from failure_device import load_failures
    require(manifest["prior_review"] == "prior-review.json", "Unexpected prior review reference.")
    previous = read(root / manifest["prior_review"])
    old_patch = root / "prior-fix.patch"
    repo = root / "project"
    require(previous["approved"] is False and previous["standards_met"] is False
            and previous["test_brief"] and previous["reason"].strip()
            and previous["base"] == manifest["base"] and previous["commit"] != manifest["candidate"]
            and sha(old_patch.read_bytes()) == previous["patch_sha256"]
            and reviewed_tree(repo, manifest["base"], old_patch) == previous["tree"]
            and previous["tree"] != manifest["candidate_tree"] and previous["apk_sha256"] != green["apk_sha256"],
            "The previous rejection must refer to a different tested candidate on the same baseline.")
    failures = load_failures(root / "failures", root / "green", repo, manifest["candidate"])
    require(failures["revision"] == manifest["candidate"] and failures["tree"] == green["tree"]
            and failures["apk_sha256"] == green["apk_sha256"], "Failure-path results belong to another candidate.")
    return {"prior_review_sha256": sha((root / manifest["prior_review"]).read_bytes()),
            "prior_review": {key: previous[key] for key in (
                "commit", "change_id", "evidence_id", "tree", "patch_sha256", "approved", "standards_met",
                "checks", "reason", "test_brief")},
            "failure_path_observations": failures}


def inputs(root):
    from device import load_evidence
    from store_device import load_store_evidence
    repo = root / "project"
    manifest = read(root / "manifest.json")
    base, commit, tree = manifest["base"], manifest["candidate"], manifest["candidate_tree"]
    require(base_of(repo) == commit
            and git(repo, "rev-list", "--parents", "-n", "1", commit).stdout.decode().split() == [commit, base]
            and git(repo, "rev-parse", commit + "^{tree}").stdout.decode().strip() == tree,
            "Candidate must be the clean, tested commit directly following the failing baseline.")
    patch_file = (root / "developer" if manifest["developer_mode"] == "live" else HERE) / "entry-fix.patch"
    patch = patch_file.read_bytes()
    require(sha(patch) == manifest["patch_sha256"] and reviewed_tree(repo, base, patch_file) == tree,
            "Published production diff does not reproduce the candidate.")
    changes = git(repo, "diff", "--name-only", "--no-renames", "-z", base, commit, "--").stdout
    changed_paths = [safe_path(path.decode()) for path in changes.rstrip(b"\0").split(b"\0")]
    require(all(p.startswith("app/src/main/") for p in changed_paths), "Unexpected change outside the app's production source.")
    paths = git(repo, "ls-tree", "-r", "--name-only", "-z", commit, "--", "app/src/main").stdout
    sources = {}
    for path in paths.rstrip(b"\0").split(b"\0"):
        name = safe_path(path.decode())
        if name.endswith((".java", ".kt", ".xml")):
            sources[name] = git(repo, "show", commit + ":" + name).stdout.decode()
    red = load_evidence(root / "red", repo, base)
    green = load_evidence(root / "green", repo, commit)
    require(red["tree"] == manifest["baseline_tree"] and green["tree"] == tree
            and red["revision"] == base and green["revision"] == commit
            and all(stage["apk_sha256"] == stage["installed_apk_sha256"] for stage in (red, green))
            and red["apk_sha256"] != green["apk_sha256"], "Installed APK identity does not match the two tested revisions.")
    check_device_pair(red, green)
    developer = developer_delivery(root, manifest, red, green, sources, changed_paths)
    writer = load_store_evidence(root / "writers", root / "green", repo, commit)
    jvm = gradle_evidence(root, commit, tree)
    task = contract(manifest["request"])
    proof = {"red": red, "green": green, "production_store": writer, "jvm": jvm,
             "developer_delivery": {k: v for k, v in developer.items() if k != "thread_digest"}}
    if "prior_review" in manifest:
        proof["rework"] = rework_evidence(root, manifest, green)
    change_id = sha(canonical({"base": base, "commit": commit, "tree": tree, "patch_sha256": sha(patch)}))
    evidence_id = sha(canonical(proof))
    docs = {"role_contract": REVIEW_GUIDE, "contract": task,
            "requirement_sources": [{"id": "chat", "text": manifest["request"]}, {"id": "original", "text": BASE_COUNT}],
            "public_api": git(repo, "show", commit + ":app/PUBLIC-API.md").stdout.decode(),
            "standards": {"team": (ROOT / "standards.md").read_text(),
                          "project": git(repo, "show", commit + ":QUALITY.md").stdout.decode()},
            "diff": patch.decode(), "candidate_sources": sources, "observations": proof,
            "public_test_sources": {p.name: p.read_text() for p in (TEST_SOURCE, HERE / "StoreProbe.java")},
            "base": base, "commit": commit, "change_id": change_id, "evidence_id": evidence_id}
    if "rework" in proof:
        docs["role_contract"] += (" 逐项核对前次评审据以退回的页面加载和失败路径，"
                                  "使用本候选的源码与设备实测举证，再依相同原始需求和团队标准独立裁决。")
    identity = {"base": base, "commit": commit, "tree": tree, "patch_sha256": sha(patch),
                "developer": developer,
                "apk_sha256": green["apk_sha256"], "suite_sha256": green["suite_sha256"],
                "change_id": change_id, "evidence_id": evidence_id, "review_input_sha256": sha(canonical(docs))}
    return docs, identity


def run(root, *, verify_only=False):
    root = Path(root).resolve(strict=True)
    target = root / "review.json"
    with (root / "review.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        docs, identity = inputs(root)
        existing = target.is_file()
        if existing:
            record = read(target)
            require(record["identity"] == identity, "Review belongs to different source, APK or observations.")
            review, receipt = record["review"], record["receipt"]
            require(record["result_sha256"] == sha(canonical([identity, review, receipt])), "Stored review has changed.")
        else:
            require(not verify_only, "No existing review to verify.")
            rooms = Rooms(root / "project", {"reviewer": {"backend": "codex", "model": MODEL}})
            schema = review_schema(docs["contract"], identity["change_id"], identity["evidence_id"], identity["commit"])
            try:
                review = rooms.call("reviewer", docs, schema)
            except ModelCallError as exc:
                failures = root / "review-transport-errors.json"
                previous = read(failures) if failures.is_file() else []
                save(failures, previous + [{"kind": exc.kind, "usage": exc.usage, "identity": identity["review_input_sha256"]}])
                raise
            receipt = rooms.calls[-1]["receipt"]
        require(receipt_ok(receipt, "reviewer", MODEL), "Could not verify the isolated reviewer's model receipt.")
        require(sha(receipt["thread_id"].encode()) != identity["developer"].get("thread_digest"),
                "Developer and reviewer must have separate role sessions.")
        approved = check_review(review, docs["contract"], identity["change_id"], identity["evidence_id"], identity["commit"])
        errors = root / "review-transport-errors.json"
        verified = {"identity": identity, "approved": approved, "review": review, "receipt": receipt,
                    "prior_transport_errors": read(errors) if errors.is_file() else [],
                    "result_sha256": sha(canonical([identity, review, receipt]))}
        if existing:
            require(verified == record, "Review summary does not match the role's verdict.")
        else:
            require(inputs(root)[1] == identity, "Review inputs changed while the reviewer was running.")
            save(target, verified)
        return verified


def public_summary(record):
    identity = record["identity"]
    return {**identity, "developer": {k: v for k, v in identity["developer"].items() if k != "thread_digest"},
            "approved": record["approved"], "model": record["receipt"]["model"], "accepted_call_usage": record["receipt"].get("usage"),
            "prior_transport_errors": record["prior_transport_errors"],
            "checks": record["review"]["checks"], "reason": record["review"]["reason"]}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--verify-only", action="store_true")
    parser.add_argument("--public", action="store_true", help="Print a summary without session identifiers.")
    args = parser.parse_args()
    result = run(args.output, verify_only=args.verify_only)
    print(json.dumps(public_summary(result), ensure_ascii=False, indent=2) if args.public else
          f"{'approved' if result['approved'] else 'needs_changes'} {result['identity']['commit']}")
    raise SystemExit(0 if result["approved"] else 1)
