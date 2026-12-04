"""Recheck the first Android handoff with a tester-only correction and same-production device evidence."""
import argparse
from dataclasses import dataclass
import fcntl
from pathlib import Path
import re
import sys
import tempfile
from types import SimpleNamespace

from run import MODEL, ROOT, digest, materials, require
from common import ROLES, STR, blobs, git, obj, read, save, sha
from rooms import Rooms
from workflow import REVIEW_GUIDE, check_review, review_schema
from review_context import review_with_sources

sys.path.insert(0, str(ROOT / "adapters/android"))
import android_engine as android

TASK = ":app:testDebugUnitTest"


@dataclass
class FirstHandoff:
    repo: Path
    standards: dict
    contract: dict
    sources: list
    plan: dict
    review: dict
    gradle: dict
    production_patch: bytes
    production: dict
    tests: dict
    snapshot: dict
    public_files: list
    binding: dict


def applied(repo, base, patches):
    """Bind exact patch bytes to a Git tree without writing to the original repository."""
    with tempfile.TemporaryDirectory() as tmp:
        git(repo, "clone", "--no-checkout", "--shared", "--", str(repo), tmp)
        git(tmp, "read-tree", base)
        for patch in patches:
            git(tmp, "apply", "--cached", "--whitespace=nowarn", "-", data=patch)
        tree = git(tmp, "write-tree").stdout.decode().strip()
        paths = git(tmp, "diff", "--name-only", "-z", base, tree, "--").stdout.rstrip(b"\0").decode().split("\0")
        return tree, blobs(tmp, tree, paths)


def original(exp):
    manifest, standards, _, _, sources = materials(exp)
    folder = exp / "handoff"
    base = manifest["base"]
    repo = exp / "project"
    case = exp / "cases/complete/extract-check-v1"
    contract = read(case / "contract.json")
    require(digest(contract) == read(case / "trace.json")["contract_sha256"], "协调者合同已改变。")
    plan = read(folder / "android/discovery.json")
    report = read(folder / "android/report.json")
    previous = read(folder / "review.json")
    calls = read(folder / "calls.json")
    require({c["role"] for c in calls} == {"developer", "tester", "reviewer"}
            and all(c["receipt"]["model"] == MODEL and c["receipt"]["backend"] == "codex"
                    and c["receipt"]["role"] == c["role"] for c in calls), "首次交接模型或岗位不符。")
    evidence = read(folder / "android/gradle-evidence.json")
    parts = [(folder / ("android/" + name + ".patch")).read_bytes() for name in ("production", "tests", "change")]
    change_id = digest({"base_commit": base, "patch_sha256": sha(parts[2])})
    require(previous["approved"] is False and previous["change_id"] == evidence["change_id"] == report["change_id"] == change_id
            and digest(evidence) == previous["evidence_id"] == report["evidence_id"] and evidence["base_commit"] == base
            and evidence["tasks"][0]["task"] == TASK, "首轮退回意见与原补丁和 Gradle 证据不匹配。")
    p_tree, prod = applied(repo, base, parts[:1])
    _, tests = applied(repo, base, parts[1:2])
    candidate_tree = applied(repo, base, [parts[2]])[0]
    require(applied(repo, base, parts[:2])[0] == candidate_tree and len(tests) == 1
            and set(prod) == set(report["changed_production"]) and set(tests) == set(report["changed_tests"]),
            "首轮两份角色补丁与整份已测候选不同。")
    snapshot, proots, troots, public = android.snapshot(repo, base, plan)
    require(all(android.allowed_edit(p, proots, "developer") for p in prod)
            and all(android.allowed_edit(p, troots, "tester") for p in tests), "原始角色补丁越过岗位边界。")
    state = {"base": base, "production_tree": p_tree, "production_patch_sha256": sha(parts[0]),
             "initial_change_id": change_id, "initial_evidence_id": digest(evidence), "contract_sha256": digest(contract)}
    return FirstHandoff(repo, standards, contract, sources["complete"], plan, previous, evidence,
                        parts[0], prod, tests, snapshot, public, state)


def tester_materials(first):
    path, = first.tests
    original_text = first.tests[path][0].decode()
    candidate = first.gradle["tasks"][0]["candidate"]
    failed = [c for c in candidate["cases"] if c["status"] == "failed"]
    require(candidate["failures"] == len(failed) == 1, "本例预期首轮仅有一个失败用例。")
    name = failed[0]["method_name"]
    method = re.search(r"(?ms)^    public void " + re.escape(name) + r"\(\) \{\n(.*?)^    \}", original_text)
    require(method, "未定位首轮测试者的失败方法。")
    docs = {"role_contract": "请独立修订指定失败方法，仅返回不含方法声明和外层花括号的 Java 方法体正文。保留可执行的业务断言。"
            "本轮运行现有依赖下的本地 JVM 单元测试；独立模拟器阶段负责观察点击后的真实界面文案。按各自能观察到的结果验证。"
            "原来通过的全部方法由调度程序逐字保留。",
            "contract": first.contract, "standards": first.standards, "public_context": android.texts(first.snapshot, first.public_files),
            "previous_tester_file": {path: original_text}, "failed_method": name,
            "previous_test_results": candidate["cases"], "observable_test_requests": first.review["test_brief"]}
    return docs, original_text, method


def reconstruct_test(first, result):
    docs, original_text, method = tester_materials(first)
    replacement = result["method_body"]
    require(replacement.strip() and not any(token in replacement for token in ("@Test", "@Ignore", "```")),
            "测试者未返回单个可执行方法体。")
    # Only this captured method body can change. Includes, annotations, other tests and their names stay byte-identical.
    replacement = "\n".join("        " + line if line.strip() else "" for line in replacement.strip().splitlines()) + "\n"
    fixed = original_text[:method.start(1)] + replacement + original_text[method.end(1):]
    path, = first.tests
    return {"binding": first.binding, "file": path, "failed_method": docs["failed_method"], "content": fixed,
            "prior_sha256": sha(first.tests[path][0]), "revised_sha256": sha(fixed.encode())}


def test_fix(out, rooms, first):
    docs, _, _ = tester_materials(first)
    require(not (out / "tester-input.json").exists(), "已启动过测试者，请检查首次结果并从下一阶段恢复。")
    save(out / "tester-input.json", docs)
    result = rooms.call("tester", docs, obj({"method_body": STR}))
    save(out / "tester-response.json", result)
    save(out / "tester-calls.json", rooms.calls)
    revision = reconstruct_test(first, result)
    save(out / "test-revision.json", revision)
    print("测试者已独立修订", revision["failed_method"], flush=True)


def gradle(out, rooms, first):
    repo, plan, tests, state = first.repo, first.plan, first.tests, first.binding
    revision = read(out / "test-revision.json")
    path, = tests
    fixed = revision["content"].encode()
    require(revision["binding"] == state and path == revision["file"]
            and revision["prior_sha256"] == sha(tests[path][0]) and sha(fixed) == revision["revised_sha256"],
            "测试修订与原作业不同。")
    require(not (out / "gradle").exists(), "此目录已开始过 Gradle 重测，请查看首次结果。")
    changed_test = {path: (fixed, tests[path][1])}
    records, direct = android.task_plan(plan)
    require(list(direct) == [TASK] and len(records) == 1, "重测任务与已发现的当前模块不同。")
    original_check, = first.gradle["checks"]["tasks"]
    methods = {TASK: {tuple(method) for method in original_check["declared_tests"]}}
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        test_patch = android.create_patch(tmp / "patch", {}, changed_test)
        change = first.production_patch + test_patch
        tested_tree, delivered = applied(repo, state["base"], [change])
        require(delivered == {**first.production, **changed_test}, "候选 Git 树与实际执行的每个改动文件不同。")
        for name, content in (("production.patch", first.production_patch), ("tests.patch", test_patch), ("change.patch", change)):
            (out / name).write_bytes(content)
        results, checks, _ = android.run_tasks(tmp, out, {"require_red": True, "gradle_version": "8.13"},
                                               records, first.snapshot, changed_test, delivered, methods, methods,
                                               SimpleNamespace(check_public=rooms.check))
    evidence = {"base_commit": state["base"], "change_id": digest({"base_commit": state["base"], "patch_sha256": sha(change)}),
                "tree": tested_tree, "production_tree": state["production_tree"], "tasks": results,
                "checks": {"passed": all(row["passed"] for row in checks), "tasks": checks, "require_red": True}}
    save(out / "gradle-evidence.json", evidence)
    before = first.gradle["tasks"][0]["candidate"]["cases"]
    after = results[0]["candidate"]["cases"]
    require(evidence["checks"]["passed"] and {(c["class_name"], c["method_name"]) for c in before}
            == android.observe(results[0]["candidate"], "passed") and len(after) == len(before)
            and all(c["status"] == "passed" for c in after), "候选 Gradle 或既有用例未全部通过，见 gradle-evidence.json。")
    print("基线", results[0]["baseline"]["failures"], "项失败，候选", len(after), "项全过", flush=True)


def reviewed_inputs(exp, out, first):
    from favorites_device import fixtures, load_evidence
    repo, prod, tests, state = first.repo, first.production, first.tests, first.binding
    patch = (out / "change.patch").read_bytes()
    test_patch = (out / "tests.patch").read_bytes()
    raw_prod = (out / "production.patch").read_bytes()
    require(raw_prod == first.production_patch and patch == raw_prod + test_patch, "复审生产补丁或合成补丁与实测版本不同。")
    tree, changes = applied(repo, state["base"], [patch])
    revision = read(out / "test-revision.json")
    path, = tests
    require(tester_materials(first)[0] == read(out / "tester-input.json")
            and reconstruct_test(first, read(out / "tester-response.json")) == revision
            and revision["binding"] == state and set(changes) == set(prod) | {path}
            and all(changes[p] == body for p, body in prod.items())
            and changes[path][0] == revision["content"].encode()
            and sha(changes[path][0]) == revision["revised_sha256"], "候选应用代码或测试源码已变化。")
    gradle_proof = read(out / "gradle-evidence.json")
    change_id = digest({"base_commit": state["base"], "patch_sha256": sha(patch)})
    require(gradle_proof["base_commit"] == state["base"] and gradle_proof["tree"] == tree
            and gradle_proof["change_id"] == change_id and gradle_proof["checks"]["passed"], "Gradle 证据没有对应当前补丁。")
    item, = gradle_proof["tasks"]
    require(item["task"] == TASK and item["baseline"]["status"] == "tests_failed" and item["candidate"]["status"] == "passed"
            and item["candidate"]["failures"] == item["candidate"]["skipped"] == 0
            and android.observe(item["candidate"], "passed") == {(c["class_name"], c["method_name"])
                 for c in first.gradle["tasks"][0]["candidate"]["cases"]}, "基线、候选或测试方法集合不符。")
    for phase in ("baseline", "candidate"):
        folder = out / "gradle/01" / phase
        result = read(folder / "gradle.json")
        require(result == item[phase] and result["xml_sha256"] and all(
            re.fullmatch(r"junit-[1-9]\d*\.xml", name) and sha((folder/name).read_bytes()) == value
            for name, value in result["xml_sha256"].items()), "原始 Gradle 或 JUnit 证据已变化。")
    device = load_evidence(exp)
    require(all(device[k] == state[k] for k in ("production_tree", "production_patch_sha256"))
            and device["base_commit"] == state["base"] and gradle_proof["production_tree"] == device["production_tree"],
            "设备证据与重测 APK 的生产树、开发者补丁或基线不同。")
    probe = fixtures()["FavoritesProbe.java"]
    require(sha(probe) == device["test_fixture_sha256"]["FavoritesProbe.java"], "设备探针源码与执行回执不符。")
    evidence = {**gradle_proof, "device": device, "gradle_evidence_sha256": digest(gradle_proof),
                "device_evidence_sha256": digest(device), "production_patch_sha256": sha(raw_prod),
                "tester_patch_sha256": sha(test_patch)}
    eid = digest(evidence)
    docs = {"contract": first.contract, "requirement_sources": first.sources, "standards": first.standards, "role_contract": REVIEW_GUIDE,
            "diff": patch.decode(), "public_context": android.texts(first.snapshot, first.public_files),
            "test_rework": {"prior_review": first.review["test_brief"], "original_failed_case": revision["failed_method"],
                            "device_test_source": "设备探针由示例独立执行。Gradle 与设备测试分别提供 JVM 和界面行为断言。",
                            "device_probe": {"FavoritesProbe.java": probe.decode()}},
            "gradle_evidence": evidence, "change_id": change_id, "evidence_id": eid}
    paths = {p for p in set(first.snapshot) | set(prod) if android.allowed_edit(p, first.plan["production_roots"], "developer")}
    return docs, patch, paths


def review(exp, out, rooms, inputs):
    docs, patch, paths = reviewed_inputs(exp, out, inputs)
    require(not (out / "review-context.json").exists(), "本次复审已经启动过；请使用 verify 重核原结论。")
    save(out / "evidence.json", docs["gradle_evidence"])
    result = review_with_sources(rooms, docs, review_schema(docs["contract"], docs["change_id"], docs["evidence_id"]),
                                 repo=inputs.repo, base=inputs.binding["base"], patch=patch, production_paths=paths,
                                 audit_path=out / "review-context.json")
    save(out / "review.json", result)
    save(out / "reviewer-calls.json", rooms.calls)
    summary = checked_summary(exp, out, inputs)
    save(out / "summary.json", summary)
    print("补测复审", "通过" if summary["approved"] else "退回", out / "summary.json", flush=True)
    return summary["approved"]


def checked_summary(exp, out, inputs):
    docs, patch, _ = reviewed_inputs(exp, out, inputs)
    result = read(out / "review.json")
    audit = read(out / "review-context.json")
    require(docs["gradle_evidence"] == read(out / "evidence.json") and audit["status"] == "completed"
            and audit["review_sha256"] == digest(result)
            and all(audit["binding"][k] == v for k, v in (("change_id", docs["change_id"]), ("evidence_id", docs["evidence_id"]),
                    ("tree", docs["gradle_evidence"]["tree"]), ("patch_sha256", sha(patch)))), "最终意见与送审材料不同。")
    approved = check_review(result, docs["contract"], docs["change_id"], docs["evidence_id"])
    calls = read(out / "tester-calls.json") + read(out / "reviewer-calls.json")
    require([c["role"] for c in calls] == ["tester"] + ["reviewer"] * len(audit["calls"])
            and all(c["receipt"]["role"] == c["role"] and c["receipt"]["model"] == MODEL
                    and c["receipt"]["backend"] == "codex" and c["receipt"]["environment_access"] is False
                    and c["receipt"]["reachable_mcp_services"] == 0 for c in calls)
            and len({c["receipt"]["thread_id"] for c in calls}) == len(calls)
            and [c["receipt"] for c in calls[1:]] == [c["receipt"] for c in audit["calls"]], "岗位复核回执不完整。")
    return {**inputs.binding, "change_id": docs["change_id"], "evidence_id": docs["evidence_id"],
            "review_sha256": digest(result), "approved": approved, "model": MODEL,
            "gradle_candidate": docs["gradle_evidence"]["tasks"][0]["candidate"]["status"],
            "device_evidence_sha256": docs["gradle_evidence"]["device_evidence_sha256"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path, help="已完成首次交接的协调者实验目录")
    parser.add_argument("--stage", choices=("tester", "gradle", "review", "verify"), required=True)
    args = parser.parse_args()
    exp = args.output.expanduser().resolve(strict=True)
    out = exp / "handoff-recheck"
    if args.stage == "verify":
        # No new directories, file locks, model calls, APK builds or regenerated artifacts on replay.
        summary = checked_summary(exp, out, original(exp))
        require(summary == read(out / "summary.json"), "留存的复审摘要已变化。")
        print("已重核原复审", "通过" if summary["approved"] else "退回", out / "summary.json", flush=True)
        return 0 if summary["approved"] else 1
    out.mkdir(exist_ok=True)
    with (out / "stage.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        inputs = original(exp)
        rooms = Rooms(exp / "project", {role: {"backend": "codex", "model": MODEL} for role in ROLES})
        if args.stage == "tester":
            test_fix(out, rooms, inputs)
        elif args.stage == "gradle":
            gradle(out, rooms, inputs)
        else:
            return 0 if review(exp, out, rooms, inputs) else 1


if __name__ == "__main__":
    raise SystemExit(main())
