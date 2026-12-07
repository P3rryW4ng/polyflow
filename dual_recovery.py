"""Evidence-based branch ordering and Git conflict repair for dual jobs."""
import ast
from importlib.util import resolve_name
from pathlib import Path
import re
import tempfile

from archive_job import _data
from common import DEV, TESTER, WorkflowError, blobs, make_patch, obj, safe_path, save, sha, text_files
from policy import enforce
from project import inspect_project
from subtask_flow import _clean_base, _commit_tree, _generic_suite, _git, _patched_tree
import workflow


def _module(path):
    name = path.removeprefix("src/").removesuffix(".py").replace("/", ".")
    return name.removesuffix(".__init__")


def _imports(path, body):
    for node in ast.walk(ast.parse(body)):
        if isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if node.level:
                package = _module(path) if path.endswith("/__init__.py") else _module(path).rpartition(".")[0]
                try:
                    module = resolve_name("." * node.level + module, package)
                except ImportError:
                    continue
            yield from ((module, name.name) for name in node.names)


def _definitions(body):
    return {node.name for node in ast.parse(body).body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))}


def _missing_import(repo, base, before, provider, consumer, log):
    provided = {_module(path): path for path in provider["changed_sources"]}
    base_paths = set(inspect_project(repo, base)["production_files"])
    try:
        for path, (body, _) in blobs(repo, before, consumer["changed_sources"]).items():
            for module, symbol in _imports(path, body):
                source = provided.get(module)
                if source is None:
                    continue
                missing_module = f"ModuleNotFoundError: No module named '{module}'"
                missing_symbol = f"ImportError: cannot import name '{symbol}' from '{module}'"
                new = blobs(repo, provider["commit"], [source])[source][0]
                if symbol not in _definitions(new):
                    continue
                old = blobs(repo, base, [source])[source][0] if source in base_paths else None
                if old is None and missing_module in log:
                    message = missing_module
                elif old is not None and symbol not in _definitions(old) and missing_symbol in log:
                    message = missing_symbol
                else:
                    continue
                return {"module": module, "symbol": symbol, "consumer_file": path,
                        "provider_file": source, "diagnostic": message}
    except SyntaxError:
        return None
    return None


def _run_probe(repo, commit, config, out, rooms, declared):
    _, result = next(_generic_suite(repo, commit, config, out))
    rooms.check(result)
    observed = {(c["source"], c["method_name"]) for c in result["cases"] if c["status"] == "passed"}
    artifacts = ["check.log", "checks.json"]
    if result.get("case_artifact"):
        artifacts.append(result["case_artifact"])
    return {"candidate_commit": commit, "status": result["status"], "executed": result["executed"],
            "declared_passed": all((c["source"], c["method"]) in observed for c in declared),
            "artifacts": {f"suite/{name}": sha(_data(out / "suite" / name))
                          for name in artifacts}}, result


def dependency_replay(repo, base, provider, consumer, evidence, original, out, config, rooms, task, checkout, ref):
    """Try exactly the retained patch on the already accepted sibling commit."""
    if evidence is None or evidence["candidate"]["status"] not in {"tests_failed", "error"}:
        return None
    patch = _data(original / "change.patch")
    if sha(patch) != consumer["patch_sha256"]:
        raise WorkflowError("重排前原分支补丁已改变。")
    log = _data(original / "candidate/check.log")
    if sha(log) != consumer["candidate_log_sha256"]:
        raise WorkflowError("重排前原分支失败输出已改变。")
    before = _patched_tree(repo, base, patch)
    match = _missing_import(repo, base, before, provider, consumer, log.decode(errors="replace"))
    if match is None:
        return None
    rooms.check(match)
    out.mkdir()
    declared = evidence["tests"]
    replay = {"kind": "runtime_dependency", "consumer": consumer["id"], "provider": provider["id"],
              "import": match, "patch_sha256": sha(patch), "tester_patch_sha256": evidence["deliveries"]["tester"]["sha256"],
              "on_base": {"commit": base, "tree": before, "status": evidence["candidate"]["status"],
                          "executed": evidence["candidate"]["executed"], "log_sha256": sha(log)},
              "on_provider": {"commit": provider["commit"]}, "status": "failed"}
    try:
        after = _patched_tree(repo, provider["commit"], patch)
    except WorkflowError:
        replay["reason"] = "原补丁无法应用到提供接口的已验收提交。"
        return replay, None
    commit = _commit_tree(repo, after, [provider["commit"]], task["title"])
    probe, _ = _run_probe(repo, commit, config, out / "on-provider", rooms, declared)
    probe["tree"] = after
    replay["on_provider"].update(probe)
    save(out / "comparison.json", replay)
    if probe["status"] != "passed" or not probe["declared_passed"]:
        replay["reason"] = "同一补丁与用例放到提供接口的提交上仍失败。"
        return replay, None

    _clean_base(checkout, ref, base)
    _git(checkout, "checkout", "--detach", "--no-overwrite-ignore", "-q", provider["commit"], "--")
    _clean_base(checkout, ref, base, head=provider["commit"])
    rooms.rework_reason = "dependency_retest"
    rooms.stage = "tester"
    approved = rooms.call("tester", {"role_contract":
        "按本组合同核对原来已经登记的验收用例及文件，再从所给用例清单返回全部应重测的方法及验收编号。保留原用例和断言。",
        "contract": task["contract"], "parent_commit": provider["commit"],
        "retained_tests": text_files(blobs(repo, before, consumer["changed_tests"]), consumer["changed_tests"]),
        "declared_cases": declared}, obj({"cases": TESTER["properties"]["cases"]}))
    expected = {(row["source"], row["method"]): row["acceptance_ids"] for row in declared}
    confirmed = workflow.expected_cases(approved, set(consumer["changed_tests"]), task["contract"]["acceptance"])
    if confirmed != expected:
        replay["reason"] = "测试者重测清单没有保留原来全部用例及验收关联。"
        return replay, None
    retest, candidate = _run_probe(repo, commit, config, out / "retest", rooms, declared)
    replay["retest"] = retest
    if retest["status"] != "passed" or not retest["declared_passed"]:
        replay["reason"] = "重排后的独立重测未通过。"
        return replay, None

    _clean_base(checkout, ref, base, head=provider["commit"])
    _git(checkout, "update-ref", "--no-deref", ref, commit, base)
    _git(checkout, "checkout", "--detach", "--no-overwrite-ignore", "-q", commit, "--")
    _clean_base(checkout, ref, commit)
    replay_evidence = {"base_commit": provider["commit"], "candidate_commit": commit, "candidate": candidate, "gate": True,
                       "baseline_commit": base, "baseline": evidence["baseline"],
                       "original_evidence_id": consumer["evidence_id"], "patch_sha256": sha(patch),
                       "tests": [{**row, "candidate": "passed"} for row in declared]}
    replay.update(status="passed", commit=commit)
    save(out / "evidence.json", replay_evidence)
    return replay, replay_evidence


def merge_trees(repo, parents, out):
    result = _git(repo, "merge-tree", "--write-tree", "--name-only", "--messages", "-z", *parents, check=False)
    if result.returncode not in (0, 1):
        raise WorkflowError("Git 无法计算两个子提交的合并树。")
    head, empty, records = result.stdout.partition(b"\0\0")
    if result.returncode == 1 and not empty:
        raise WorkflowError("Git 未返回可识别的冲突位置。")
    oid, *paths = head.rstrip(b"\0").decode().split("\0")
    if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", oid):
        raise WorkflowError("Git 返回的合并树无效。")
    conflicts = sorted({safe_path(path) for path in paths if path})
    messages = [line.rstrip() for line in records.decode().split("\0") if line.startswith("CONFLICT ")]
    if result.returncode == 1 and not conflicts:
        raise WorkflowError("Git 报告冲突但没有给出路径。")
    audit = {"exit_code": result.returncode, "tree": oid, "paths": conflicts, "messages": messages,
             "git_output": result.stdout.decode()}
    save(out / "merge-attempt.json", audit)
    return audit


def resolve_conflicts(repo, base, parents, merge, plan, standards, docs, contract, rooms, out):
    """Limit developer output to Git's conflicted production files."""
    paths = merge["paths"]
    production = set(plan["production_files"])
    if not set(paths) <= production:
        raise WorkflowError("Git 冲突触及测试或授权生产范围外的路径，需检查后重新处理。")
    preview = _commit_tree(repo, merge["tree"], parents, "Inspect Git trial merge")
    merged_plan = inspect_project(repo, preview)
    if not merged_plan["supported"]:
        raise WorkflowError("试合并的树已失去受支持的测试入口。")
    snapshot = blobs(repo, merge["tree"], merged_plan["snapshot_files"])
    public = text_files(snapshot, plan["public_files"])
    rooms.rework_reason = "merge_resolution"
    rooms.stage = "developer"
    developer = rooms.call("developer", {"role_contract": workflow.DEV_GUIDE +
        "\n只解决 Git 标出的生产文件冲突，同时保留两份合同明确要求的行为。返回这些文件的完整内容。",
        "contract": contract, "requirement_sources": docs, "public_context": public, "standards": standards,
        "base_commit": base, "baseline_conflict_files": text_files(blobs(repo, base, paths), paths),
        "conflict_files": text_files(snapshot, paths), "git_conflicts": merge["messages"],
        "branch_diffs": [workflow.checkpoint_diff(repo, base, parent) for parent in parents]}, DEV)
    repairs = workflow.changes_for(developer, "developer", merged_plan, snapshot)
    if set(repairs) != set(paths) or any(re.search(rb"(?m)^(?:<{7}|={7}|>{7}|\|{7})(?: |$)", body)
                                        for body, _ in repairs.values()):
        raise WorkflowError("解决补丁必须覆盖 Git 报告的生产冲突，并清除冲突标记。")
    enforce(standards["machine_rules"], repairs)
    with tempfile.TemporaryDirectory(prefix="polyflow-resolve-") as temp:
        patch = make_patch(Path(temp), snapshot, repairs)
    rooms.check(patch.decode())
    (out / "resolution.patch").write_bytes(patch)

    rooms.stage = "tester"
    tester = rooms.call("tester", {"role_contract": workflow.TEST_GUIDE +
        "\n为整合后的行为独立新增验收用例，覆盖两项明确行为在同一输入场景下可分别调用。",
        "contract": contract, "public_context": public, "standards": standards,
        "existing_tests": text_files(snapshot, merged_plan["test_files"])}, TESTER)
    tests = workflow.changes_for(tester, "tester", merged_plan, snapshot)
    expected = workflow.expected_cases(tester, tests, contract["acceptance"])
    enforce(standards["machine_rules"], tests)
    with tempfile.TemporaryDirectory(prefix="polyflow-resolve-tests-") as temp:
        test_patch = make_patch(Path(temp), snapshot, tests)
    rooms.check(test_patch.decode())
    (out / "resolution-tests.patch").write_bytes(test_patch)
    resolved = _patched_tree(repo, merge["tree"], patch)
    resolved = _patched_tree(repo, resolved, test_patch)
    return resolved, {"patch_sha256": sha(patch), "tester_patch_sha256": sha(test_patch),
                      "tests": [{"source": path, "method": method, "acceptance_ids": ids}
                                for (path, method), ids in expected.items()]}
