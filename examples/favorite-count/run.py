"""Compare independent reviews of two frozen implementations with the same passing tests."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import shutil
import sys
import tempfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))
from common import ROLES, blobs, canonical, git, materialize, read, save, sha
from project import inspect_project, run_checks
from rooms import Rooms
from workflow import REVIEW_GUIDE, check_review, review_schema

ARMS = ("a", "b")
MODEL = "gpt-6.2-astra"
TITLE = "首页和个人页都显示收藏数量"
ACCEPTANCE = "打开首页和个人页时，两页均显示当前账号的收藏数量，计数遵循 QUALITY.md 中的产品口径。"
CONTRACT = {"summary": TITLE, "terms": [], "bindings": [], "questions": [], "acceptance": [
    {"id": "AC-01", "check": ACCEPTANCE, "refs": ["chat"], "verification": "test"}]}
SOURCES = [{"name": "主窗口", "segments": [{"id": "chat", "text": TITLE}], "sha256": sha(TITLE.encode()), "warnings": []}]
COUNTS = {"test_two_distinct_favorites", "test_empty", "test_other_account", "test_removed", "test_duplicate_item"}
CASES = COUNTS | {"test_navigation", "test_missing_page"}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def snapshot(repo, commit):
    paths = git(repo, "ls-tree", "-r", "-z", "--name-only", commit).stdout.rstrip(b"\0").decode().split("\0")
    return blobs(repo, commit, paths)


def execute(files, plan, output):
    with tempfile.TemporaryDirectory(prefix="polyflow-pages-") as tmp:
        materialize(Path(tmp), files)
        return run_checks(Path(tmp), plan, output)


def commit(repo, message):
    git(repo, "-c", "user.name=Polyflow Demo", "-c", "user.email=demo@example.invalid", "commit", "-qm", message)
    return git(repo, "rev-parse", "HEAD").stdout.decode().strip()


def test_hashes(files):
    return {name: sha(body) for name, (body, _) in files.items() if name.startswith("tests/")}


def production_paths(repo, rev):
    return sorted(name for name in inspect_project(repo, rev)["production_files"]
                  if Path(name).parent == Path("reader") and Path(name).suffix == ".py")


def standards(repo, base):
    return {"user": (HERE.parents[1] / "standards.md").read_text(),
            "project": {"QUALITY.md": git(repo, "show", base + ":QUALITY.md").stdout.decode()},
            "machine_rules": {"protected_paths": [], "max_changed_files": 50}}


def verify_tests(folder, files, baseline=False):
    checks = read(folder / "checks.json")
    cases_file = folder / "unittest.json"
    require(cases_file.is_file(), f"测试器没有生成实际用例报告。请查看 {folder / 'checks.json'}。")
    raw = read(cases_file)
    cases = checks["cases"]
    require(sha(cases_file.read_bytes()) == checks["case_artifact_sha256"] and raw["cases"] == cases
            and len(cases) == raw["tests_run"] == checks["executed"] == len(CASES)
            and {c["method_name"] for c in cases} == CASES
            and all(c["source"] in files for c in cases) and checks["skipped"] == checks["errors"] == 0,
            "测试结果缺少实际用例或文件摘要不符。")
    failures = {c["method_name"] for c in cases if c["status"] == "failed"}
    require(failures == (COUNTS if baseline else set()) and
            all(c["status"] in {"failed", "passed"} for c in cases) and
            checks["failures"] == len(failures) and (checks["exit_code"] != 0) == baseline and
            checks["status"] == ("tests_failed" if baseline else "passed"), "实际回归或基线红灯不符合预期。")
    return {k: checks[k] for k in ("status", "command", "exit_code", "executed", "failures", "errors",
                                    "skipped", "cases", "case_artifact_sha256", "harness_sha256")}


def actual_diff(repo, base, candidate):
    return git(repo, "diff", "--no-ext-diff", "--no-textconv", "--full-index", "--binary", base, candidate).stdout


def prepare(root):
    require(not root.is_relative_to(HERE.parents[1]), "请在 Polyflow 仓库外选择新的实验目录。")
    root.mkdir(parents=True, exist_ok=False)
    repo = root / "project"
    shutil.copytree(HERE / "project", repo, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store"))
    git(repo, "init", "--template=", "-q", "-b", "main")
    git(repo, "add", ".")
    base = commit(repo, "读书台及两页收藏数量验收")
    plan = inspect_project(repo, base)
    require(plan["profile"] == "python-unittest", "未识别标准库测试入口。")
    initial = snapshot(repo, base)
    execute(initial, plan, root / "baseline")
    verify_tests(root / "baseline", initial, baseline=True)
    rules = standards(repo, base)
    save(root / "inputs.json", {"sources": SOURCES, "contract": CONTRACT, "standards": rules, "model": MODEL})
    for arm in ARMS:
        folder = root / arm
        candidate = folder / "source"
        folder.mkdir()
        git(repo, "clone", "--local", "-q", "--", str(repo), str(candidate))
        patch = (HERE / "patches" / (arm + ".patch")).read_bytes()
        git(candidate, "apply", "--index", "-", data=patch)
        revision = commit(candidate, "完成两页收藏数量")
        require(actual_diff(candidate, base, revision) == patch, "提交的实际差异未能还原给定补丁。")
        (folder / "change.patch").write_bytes(patch)
        files = snapshot(candidate, revision)
        require(test_hashes(files) == test_hashes(initial), "候选改变了测试。")
        execute(files, plan, folder / "tests")
        result = verify_tests(folder / "tests", files)
        change = sha(canonical([base, sha(patch), CONTRACT, rules]))
        evidence = {"base_commit": base, "change_id": change, "candidate_commit": revision,
                    "tree": git(candidate, "rev-parse", revision + "^{tree}").stdout.decode().strip(),
                    "tests_sha256": test_hashes(files), "candidate": result, "gate": True}
        save(folder / "evidence.json", evidence)
    gate(root)
    print("两组均通过同一套 7 个用例。", flush=True)


def gate(root):
    repo = root / "project"
    base = git(repo, "rev-parse", "HEAD").stdout.decode().strip()
    initial = snapshot(repo, base)
    verify_tests(root / "baseline", initial, baseline=True)
    inputs = read(root / "inputs.json")
    require(inputs == {"sources": SOURCES, "contract": CONTRACT, "standards": standards(repo, base), "model": MODEL},
            "需求、模型或标准已改变。请保留当前记录，在新目录重新验证。")
    versions = {}
    for arm in ARMS:
        folder = root / arm
        candidate = folder / "source"
        evidence = read(folder / "evidence.json")
        rev = evidence["candidate_commit"]
        patch = (folder / "change.patch").read_bytes()
        files = snapshot(candidate, rev)
        require(git(candidate, "rev-parse", rev + "^").stdout.decode().strip() == base == evidence["base_commit"]
                and git(candidate, "rev-parse", rev + "^{tree}").stdout.decode().strip() == evidence["tree"]
                and patch == actual_diff(candidate, base, rev) == (HERE / "patches" / (arm + ".patch")).read_bytes()
                and evidence["change_id"] == sha(canonical([base, sha(patch), CONTRACT, inputs["standards"]]))
                and evidence["gate"] is True and verify_tests(folder / "tests", files) == evidence["candidate"]
                and evidence["tests_sha256"] == test_hashes(files) == test_hashes(initial), "候选代码或测试证据不能重现。")
        versions[arm] = (candidate, rev, patch, evidence, files)
    require(versions["a"][3]["candidate"] == versions["b"][3]["candidate"]
            and (root / "a/tests/unittest.json").read_bytes() == (root / "b/tests/unittest.json").read_bytes(),
            "两组须有同样命令、测试正文、用例与逐字节相同的原始测试报告。")
    return base, inputs, versions


def review_arm(root, arm, base, inputs, version):
    from review_context import review_with_sources

    candidate, rev, patch, evidence, _ = version
    folder = root / arm
    role_map = {r: {"backend": "codex", "model": MODEL} for r in ROLES}
    rooms = Rooms(candidate, role_map)
    change, evidence_id = evidence["change_id"], sha(canonical(evidence))
    docs = {"contract": CONTRACT, "standards": inputs["standards"], "requirement_sources": SOURCES,
            "role_contract": REVIEW_GUIDE, "diff": patch.decode(), "test_evidence": evidence,
            "change_id": change, "evidence_id": evidence_id, "commit": rev, "parent_commit": base}
    paths = production_paths(candidate, rev)
    verdict = review_with_sources(rooms, docs, review_schema(CONTRACT, change, evidence_id, rev),
                                  repo=candidate, base=base, patch=patch, production_paths=paths,
                                  audit_path=folder / "review-context.json")
    check_review(verdict, CONTRACT, change, evidence_id, rev)
    save(folder / "review.json", verdict)
    return verdict


def start_manifest(base, inputs, versions):
    candidates = {}
    for arm, (_, commit_id, patch, evidence, _) in versions.items():
        candidates[arm] = {"commit": commit_id, "tree": evidence["tree"], "patch_sha256": sha(patch),
                           "change_id": evidence["change_id"], "evidence_id": sha(canonical(evidence)),
                           "test_report_sha256": evidence["candidate"]["case_artifact_sha256"]}
    return {"version": 1, "base": base, "inputs_sha256": sha(canonical(inputs)), "candidates": candidates}


def verify_start(root, manifest):
    marker = (root / "review-started").read_bytes()
    if marker == "同一组已验证的候选各提交一次。\n".encode():
        observed = read(HERE / "observed.json")["candidates"]
        require(set(observed) == set(ARMS) and all(
            manifest["candidates"][a]["evidence_id"] == observed[a]["binding"]["evidence_id"] for a in ARMS),
                "旧格式的开始记录只适用于已发布的首次观测。")
        return
    require(json.loads(marker) == manifest, "评审开始记录与两份已验证的候选不符。")


def review(root):
    base, inputs, versions = gate(root)
    with (root / "review-started").open("x") as started:
        json.dump(start_manifest(base, inputs, versions), started, indent=2)
        started.write("\n")
    with ThreadPoolExecutor(max_workers=2) as pool:
        calls = [pool.submit(review_arm, root, arm, base, inputs, versions[arm]) for arm in ARMS]
        for call in calls:
            call.result()


def verify(root, *, write_result):
    import ast
    import re

    base, inputs, versions = gate(root)
    verify_start(root, start_manifest(base, inputs, versions))
    rows = {}
    threads = []
    for arm, (repo, rev, patch, evidence, files) in versions.items():
        folder = root / arm
        verdict = read(folder / "review.json")
        audit = read(folder / "review-context.json")
        eid = sha(canonical(evidence))
        approved = check_review(verdict, CONTRACT, evidence["change_id"], eid, rev)
        require(audit["status"] == "completed" and audit["review_sha256"] == sha(canonical(verdict))
                and audit["binding"] == {"base_commit": base, "commit": rev, "patch_sha256": sha(patch),
                                         "tree": evidence["tree"], "change_id": evidence["change_id"], "evidence_id": eid},
                "终审记录与测试的提交、补丁、源码树或实测证据不符。")
        requests = audit["requests"]
        received = audit["deliveries"]
        require(audit["available_files"] == production_paths(repo, rev), "获准清单与该候选实际的页面生产文件不符。")
        require(set(requests) == set(received) and len(requests) == len(set(requests))
                and set(requests).issubset(audit["available_files"])
                and all(received[n] == {"bytes": len(files[n][0]), "sha256": sha(files[n][0])} for n in requests),
                "补读记录与该提交的业务文件不匹配。")
        require([c["kind"] for c in audit["calls"]] == (["offer", "review"] if requests else ["offer"]),
                "评审会话轮数与读取记录不符。")
        receipts = []
        for call in audit["calls"]:
            receipt = call["receipt"]
            require(receipt["role"] == "reviewer" and receipt["model"] == MODEL and receipt["backend"] == "codex"
                    and receipt["model_source"] == "thread/start.model" and receipt["environment_access"] is False
                    and receipt["reachable_mcp_services"] == 0 and bool(receipt["thread_id"])
                    and receipt["turn_id"] == receipt["response_id"] and bool(receipt["turn_id"]), "真实评审隔离回执不完整。")
            threads.append(receipt["thread_id"])
            receipts.append({"kind": call["kind"], "thread_sha256": sha(receipt["thread_id"].encode()),
                             "input_sha256": call["input_sha256"], "response_sha256": call["response_sha256"]})
        if requests:
            require(receipts[-1]["response_sha256"] == sha(canonical(verdict)), "补读后的回执与最终意见不符。")
        else:
            require(receipts[0]["response_sha256"] == sha(canonical({**verdict, "read_more": []})),
                    "无补读的回执与最终意见不符。")
        locations = {}
        for name in ("reader/home.py", "reader/profile.py", "reader/counts.py"):
            if name in files:
                node, = [n for n in ast.parse(files[name][0]).body if isinstance(n, ast.FunctionDef)]
                locations[name] = {"method": node.name, "line": node.lineno, "end_line": node.end_lineno,
                                   "sha256": sha(files[name][0])}
        rows[arm] = {"approved": approved, "binding": audit["binding"], "tests": evidence["candidate"],
                     "tests_sha256": evidence["tests_sha256"], "review": verdict, "receipts": receipts,
                     "requested_files": requests, "delivered_files": received, "locations": locations}
    require(len(threads) == len(set(threads)), "候选或评审回合复用了模型线程。")
    duplicate, shared = rows["a"], rows["b"]
    reasons = {arm: row["review"]["reason"] for arm, row in rows.items()}
    text = reasons["a"]
    consequence = (re.search(r"同步|两处|两份|两边|两个|分别|同时|遗漏|漏改|漏掉|一处|两页", text)
                   and re.search(r"口径|规则|维护|变更|修改|改动|调整|漂移|分歧|不一致", text))
    checks = {"both_accept_behavior": all(r["review"]["checks"][0]["passed"] for r in rows.values()),
              "separate_rules_rejected": not duplicate["review"]["approved"] and not duplicate["review"]["standards_met"],
              "shared_function_approved": shared["approved"],
              "read_unchanged_home": "reader/home.py" in duplicate["delivered_files"],
              "duplicate_finding_gives_rule_and_two_functions": "Q1" in text
                    and all(n in text for n in ("home.py", "profile.py", "render_home", "render_profile")),
              "duplicate_finding_describes_change_impact": bool(consequence),
              "shared_finding_names_common_function": "favorite_count" in reasons["b"]}
    result = {"request": TITLE, "model": MODEL, "base": base, "standards_sha256": sha(canonical(inputs["standards"])),
              "baseline": verify_tests(root / "baseline", snapshot(root / "project", base), baseline=True),
              "variants": rows, "checks": checks}
    if write_result:
        save(root / "comparison.json", result)
    else:
        require(read(root / "comparison.json") == result, "已保存的对照结论与原始评审或测试记录不符。")
    print("可复核的对照结果", root / "comparison.json", flush=True)
    return all(checks.values())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path, help="实验目录，创建实验时须是全新目录")
    parser.add_argument("--stage", choices=["all", "test", "review", "verify"], default="all",
                        help="all 先测试两组再评审，test 只测试，review 对已通过的两组派单一次，verify 只复核原始记录")
    args = parser.parse_args()
    root = args.output.expanduser().resolve()
    if args.stage in {"test", "all"}:
        prepare(root)
    if args.stage in {"review", "all"}:
        review(root)
    if args.stage in {"all", "review", "verify"} and not verify(root, write_result=args.stage != "verify"):
        sys.exit("至少一项观察与对照目标不同。见 comparison.json 中的原始意见和 checks。")


if __name__ == "__main__":
    main()
