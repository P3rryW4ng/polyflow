"""Opt-in mutation checks on disposable Python snapshots. No approval or writeback."""
from dataclasses import dataclass
from pathlib import Path
import re
import tempfile
from time import monotonic_ns

from common import WorkflowError, materialize, read, safe_path, save, sha, snapshot_digest, text_files
from policy import enforce
from project import run_checks
import workflow


@dataclass(frozen=True)
class Mutation:
    key: str
    path: str
    body: bytes
    acceptance_id: str
    behavior: str


def variants(source, mutations):
    """Each declared fault replaces a single production file on the same clean input."""
    if not mutations:
        raise WorkflowError("缺少变异样本。")
    result = {"clean": source}
    hashes = {snapshot_digest(source)}
    for fault in mutations:
        if (not re.fullmatch("[a-z][a-z0-9_-]{0,63}", fault.key) or fault.key in result
                or safe_path(fault.path) not in source or not fault.acceptance_id or not fault.behavior):
            raise WorkflowError("变异样本的编号、文件或验收依据无效。")
        try:
            compile(fault.body, fault.path, "exec")
        except (SyntaxError, ValueError) as exc:
            raise WorkflowError("变异代码不能编译。") from exc
        files = {**source, fault.path: (fault.body, source[fault.path][1])}
        digest = snapshot_digest(files)
        if digest in hashes:
            raise WorkflowError("变异样本与对照或其他样本相同。")
        hashes.add(digest)
        result[fault.key] = files
    return result


def case_id(row):
    return row["source"], row["class_name"], row["method_name"]


def checked_cases(out, result, tests, expected=None):
    """A runner error, missing case or unexpected success cannot count as detection."""
    cases = result["cases"]
    keys = {case_id(c) for c in cases}
    failed = [c for c in cases if c["status"] == "failed"]
    if (not cases or result["errors"] or result["skipped"]
            or result["status"] != ("tests_failed" if failed else "passed")
            or result["exit_code"] != int(bool(failed)) or result["failures"] != len(failed)
            or result["executed"] != len(cases) or len(keys) != len(cases)
            or any(c["source"] not in tests or c["status"] not in ("passed","failed") for c in cases)
            or (expected is not None and keys != expected)):
        raise WorkflowError(f"测试未完整执行或用例集合不一致，不能计分。见 {out}")
    raw = out/"unittest.json"
    record = read(raw)
    if (sha(raw.read_bytes()) != result.get("case_artifact_sha256")
            or record.get("cases") != cases or record.get("tests_run") != len(cases)):
        raise WorkflowError("原始 unittest 记录与回执不符。")
    # A subtest traceback can name a helper, not the enclosing test.
    # Use the test runner's assertion events instead of parsing stderr.
    if (any(record.get(k) != 0 for k in ("errors","skips","expected_failures","unexpected_successes"))
            or not isinstance(record.get("assertions"),list)
            or set(record["assertions"]) != {c["class_name"]+"."+c["method_name"] for c in failed}):
        raise WorkflowError("失败项与实际断言事件不匹配，不能计分。")
    return keys, failed


def measure(source, tests, mutations, out):
    """Return a score only for a complete campaign with a passing control."""
    if not tests or not source or {p.casefold() for p in tests} & {p.casefold() for p in source}:
        raise WorkflowError("生产代码与测试须独立。")
    for path in (*source, *tests):
        safe_path(path)
    tasks = variants(source, mutations)
    out.mkdir(parents=True, exist_ok=False)
    expected = None
    rows = {}
    start = monotonic_ns()
    for name, production in tasks.items():
        folder = out/name
        with tempfile.TemporaryDirectory(prefix="polyflow-mutation-") as tmp:
            materialize(Path(tmp), {**production, **tests})
            result = run_checks(Path(tmp), "python-unittest", folder, record_assertions=True)
        expected, failed = checked_cases(folder, result, tests, expected)
        if name == "clean" and failed:
            raise WorkflowError("未变异的候选未通过，停止计分。")
        rows[name] = dict(source_sha256=snapshot_digest(production), failed=failed,
                          case_artifact_sha256=result["case_artifact_sha256"],
                          log_sha256=sha((folder/"check.log").read_bytes()))
    missed = [m.key for m in mutations if not rows[m.key]["failed"]]
    report = dict(elapsed_ms=(monotonic_ns()-start)/1e6, tests_sha256=snapshot_digest(tests),
                  cases=sorted(map(list,expected)), rows=rows, missed=missed,
                  detected=len(mutations)-len(missed), count=len(mutations))
    save(out/"result.json",report)
    return report


def tester_request(tests, contract, standards, project, gaps):
    """Forward only unmet behavior, existing tests and their public requirements."""
    ids = {fault.acceptance_id for fault in gaps}
    clauses = [c for c in contract["acceptance"] if c["id"] in ids]
    if not ids or ids != {c["id"] for c in clauses if c["verification"] == "test"}:
        raise WorkflowError("只为有可测验收条款的漏检行为申请补测。")
    return dict(
        role_contract=workflow.TEST_GUIDE + """
这是一次针对已确认缺口的独立补测。只新增一个 tests/test_*.py 文件。为每个缺口写独立的普通测试方法。
验证公开接口的行为，特别是依赖的返回值变化时，调用方输出是否随之改变。仅验证调用发生并不充分。
保持测试隔离，替换的依赖在每个测试结束后还原。不要检查生产源码、私有名字或指定实现方式。""",
        contract={**contract, "acceptance": clauses}, standards=standards,
        observable_test_requests=[dict(acceptance_id=f.acceptance_id, behavior=f.behavior) for f in gaps],
        existing_tests=text_files(tests, tests), owned_roots=project["test_roots"],
        runner=project["profile"], test_filename_patterns=["test_*.py"])


def additions(response, request, project, original):
    files = workflow.changes_for(response, "tester", project, original)
    if (len(files) != 1 or not re.fullmatch(r"tests/test_[a-zA-Z0-9_]+\.py", next(iter(files)))
            or next(iter(files)).casefold() in {path.casefold() for path in original}):
        raise WorkflowError("只允许新增独立测试文件。")
    enforce(request["standards"]["machine_rules"], files)
    # A related clause may be covered voluntarily. Never waive the original gap
    # or accept IDs inferred by the model outside the controller's allowlist.
    required = request["contract"]["acceptance"]
    linked = {ref for case in response["cases"] for ref in case["acceptance_ids"]}
    optional = [c for c in request.get("related_acceptance", [])
                if c["id"] in linked and c["verification"] == "test"]
    cases = workflow.expected_cases(response, files, required + optional)
    return files, cases


def compare(before, after, faults, new_files, declared):
    """Require every credited improvement to come from a linked, executed new test."""
    expected = {"clean", *(f.key for f in faults)}
    if set(before["rows"]) != expected or set(after["rows"]) != expected:
        raise WorkflowError("变异样本集合发生变化。")
    added = [dict(source=p, class_name=c, method_name=m, status="passed")
             for p, c, m in after["cases"] if p in new_files]
    originals = [case for case in after["cases"] if case[0] not in new_files]
    if originals != before["cases"] or len(added) != len(declared):
        raise WorkflowError("原用例变化，或新增用例数与声明不一致。")
    links = {}
    for row in added:
        names = workflow.executed_case_statuses([row], "python-unittest")
        matches = declared.keys() & names.keys()
        if len(matches) != 1:
            raise WorkflowError("新增用例与登记方法不匹配。")
        links[case_id(row)] = matches.pop()
    if set(links.values()) != set(declared):
        raise WorkflowError("新增测试方法绑定不唯一。")
    recovered = {}
    for name, old in before["rows"].items():
        new = after["rows"][name]
        if (old["source_sha256"] != new["source_sha256"] or
                old["failed"] != [c for c in new["failed"] if c["source"] not in new_files]):
            raise WorkflowError("样本源码或原有断言结果发生变化。")
    for fault in faults:
        failures = after["rows"][fault.key]["failed"]
        if fault.key in before["missed"] and failures:
            hits = [c for c in failures if fault.acceptance_id in declared[links[case_id(c)]]]
            if not hits:
                raise WorkflowError("补测断言与原验收条款不匹配。")
            recovered[fault.key] = hits
    return recovered
