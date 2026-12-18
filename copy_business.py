"""One isolated exact-output assertion from a copy declaration or confirmed preflight case."""
import json
import os
from pathlib import Path
import posixpath
import re
import subprocess
import tempfile

from archive_job import _data, _json
from common import WorkflowError, canonical, materialize, safe_path, save, sha, snapshot_digest
import copy_typecheck
from typescript_trace import require
from typescript_vitest import CONFIG_FILE, LOCK, PROFILE, inspect

KEY = "polyflowCopyCase"
CONFIG = "vitest.config.ts"
TITLE = "Polyflow copy exact output"
RECEIPT = "business.json"
INVALID = (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError, subprocess.SubprocessError)


def _plan(files, case=None):
    package = json.loads(files["package.json"][0])
    if case is None:
        item = package[KEY]
        require(copy_typecheck.enabled(files), "副本业务核对须先启用严格编译。")
    else:
        require(isinstance(package, dict) and KEY not in package, "写回前补建用例不能替换项目已登记的副本用例。")
        item = case
    require(isinstance(item, dict) and set(item) == {"file", "function", "args", "expected"}
            and re.fullmatch(r"[A-Za-z_$][A-Za-z0-9_$]{0,63}", item["function"])
            and isinstance(item["args"], list) and item["args"]
            and all(x is None or type(x) in (str, bool) or type(x) is int and abs(x) < 2**53
                    for x in item["args"])
            and isinstance(item["expected"], str) and len(canonical(item)) <= 4096,
            "副本业务核对须声明一个导出函数、固定标量参数和精确字符串预期。")
    plan = inspect(set(files), lambda p: files[p][0].decode(), package)
    require(plan and plan["profile"] == PROFILE and safe_path(item["file"]) in plan["production_files"]
            and [p for p in files if CONFIG_FILE.fullmatch(Path(p).name)] == [CONFIG]
            and plan["architecture"]["runner"]["config"] == CONFIG,
            "副本业务核对只支持快照内的生产函数与唯一 vitest.config.ts。")
    return item, plan


def case(files):
    try:
        return _plan(files)[0]
    except WorkflowError:
        raise
    except INVALID as exc:
        raise WorkflowError("无法验证副本业务核对声明。") from exc


def enabled(files):
    try:
        package = json.loads(files["package.json"][0])
        require(isinstance(package, dict), "项目清单无效。")
        return KEY in package and bool(case(files))
    except WorkflowError:
        raise
    except INVALID as exc:
        raise WorkflowError("无法读取项目清单。") from exc


def _probe(files, neutral, case=None):
    item, plan = _plan(files, case)
    tests = plan["test_files"]
    spec = safe_path(tests[0])
    project = {p:v for p,v in files.items() if p not in tests}
    if neutral:
        config = dict(server=dict(host="127.0.0.1"), test=dict(include=[spec], environment="node", pool="threads"))
        project[CONFIG] = b"export default " + canonical(config) + b";\n", False
    identity = dict(case=item, snapshot_sha256=snapshot_digest(files), neutral=neutral,
                    source_sha256=sha(files[item["file"]][0]), config_sha256=sha(project[CONFIG][0]),
                    lock_sha256=sha(files[LOCK][0]), command=plan["commands"][0], spec=spec)
    token = sha(canonical(item))
    module = posixpath.relpath(item["file"], posixpath.dirname(spec))
    if not module.startswith("."):
        module = "./" + module
    # Vitest serializes task.meta on both pass and failure. Recompare the actual string
    # in Python rather than inferring it from success or parsing a pretty-printed diff.
    script = f"""import {{test, expect}} from "vitest";
import {{createHash}} from "node:crypto";
import {{readFileSync}} from "node:fs";
import {{ {item["function"]} as subject }} from {json.dumps(module)};
test("{TITLE}", ({{ task }}) => {{
  const digest = path => createHash('sha256').update(readFileSync(path)).digest('hex');
  const args = {json.dumps(item["args"])};
  const actual = subject(...args);
  if (typeof actual !== "string") throw new TypeError("Expected a string result");
  task.meta.polyflow = {{token:"{token}", actual, args, cwd:process.cwd(),
    config:digest("{CONFIG}"), source:digest({json.dumps(item["file"])})}};
  expect(actual, "{token}").toBe({json.dumps(item["expected"])});
}});
"""
    project[spec] = script.encode(), False
    identity["spec_sha256"] = sha(project[spec][0])
    identity["probe_sha256"] = snapshot_digest(project)
    return project, plan, identity


def _receipt(out, identity):
    token = sha(canonical(identity["case"]))
    data = _data(out/"checks.json")
    check = json.loads(data)
    raw = _data(out/"vitest.json")
    report = json.loads(raw)
    suite, = report["testResults"]
    entry, = suite["assertionResults"]
    meta = entry["meta"]["polyflow"]
    actual = meta["actual"]
    work = Path(check["cwd"])
    report_path = work.parent/(work.name + "-runner")/"vitest.json"
    require(work.is_absolute() and work.name == "project" and work.parent.name.startswith("polyflow-case-")
            and check["command"] == [*identity["command"], "--outputFile", str(report_path)]
            and check["profile"] == PROFILE and check["lock_sha256"] == identity["lock_sha256"]
            and check["case_artifact"] == "vitest.json" and check["case_artifact_sha256"] == sha(raw)
            and check["log"] == "check.log" and suite["name"] == str(work/identity["spec"])
            and suite["message"] == "" and entry["title"] == TITLE and entry["ancestorTitles"] == []
            and meta["token"] == token and meta["cwd"] == str(work) and isinstance(actual, str)
            and meta["config"] == identity["config_sha256"] and meta["source"] == identity["source_sha256"]
            and canonical(meta["args"]) == canonical(identity["case"]["args"]),
            "副本业务核对的快照、命令或实际输出凭据不一致。")
    passed = actual == identity["case"]["expected"]
    status = "passed" if passed else "failed"
    errors = entry["failureMessages"]
    counts = dict(numTotalTests=1, numTotalTestSuites=1, numPendingTestSuites=0, numPendingTests=0,
                  numTodoTests=0, numPassedTestSuites=int(passed), numPassedTests=int(passed),
                  numFailedTests=int(not passed), numFailedTestSuites=int(not passed))
    expected = dict(status="passed" if passed else "tests_failed", executed=1, errors=0, skipped=0,
                    failures=int(not passed), exit_code=int(not passed),
                    cases=[dict(source=identity["spec"], class_name="", method_name=TITLE, status=status)])
    require(report["success"] is passed and entry["status"] == suite["status"] == status
            and canonical({k:report[k] for k in counts}) == canonical(counts)
            and canonical({k:check[k] for k in expected}) == canonical(expected)
            and (errors == [] if passed else len(errors) == 1 and errors[0].startswith("AssertionError: " + token)),
            "副本业务核对没有唯一有效的精确断言，或断言结果与实际输出不一致。")
    return dict(identity, status=status, actual=actual, cwd=str(work),
                checks_sha256=sha(data), case_artifact_sha256=sha(raw), log_sha256=sha(_data(out/"check.log")))


def run(runner, files, out, *, neutral=False, case=None):
    """Execute one temporary spec in a new sandbox, retaining the runner's original reports."""
    try:
        out = Path(out).absolute()
        require(type(neutral) is bool and out.parent.resolve() == out.parent and not os.path.lexists(out),
                "副本业务核对须使用新目录。")
        project, plan, identity = _probe(files, neutral, case)
        require(runner.lock_sha256 == identity["lock_sha256"] and
                all(runner.plan[k] == plan[k] for k in ("commands","test_files","production_files","test_roots")),
                "副本业务核对的执行计划或依赖与快照不一致。")
        with tempfile.TemporaryDirectory(prefix="polyflow-case-") as tmp:
            work = Path(tmp).resolve()/"project"
            materialize(work, project)
            check = runner.run(work, out)
            require(check["cwd"] == str(work) and check == _json(out/"checks.json")
                    and all(_data(work/p) == body and os.access(work/p, os.X_OK) == mode
                            for p,(body,mode) in project.items()), "副本业务核对的项目或回执发生变化。")
        summary = _receipt(out, identity)
        save(out/RECEIPT, summary)
        return summary
    except WorkflowError:
        raise
    except INVALID as exc:
        raise WorkflowError("未能核实副本业务断言的实际输出，请检查 Vitest 回执。") from exc


def verify(files, out, summary, *, neutral=False, case=None):
    """Validate a pass or a real mismatch. A crash cannot be treated as a mismatch."""
    try:
        out = Path(out).absolute()
        _, _, identity = _probe(files, neutral, case)
        require(type(neutral) is bool and canonical(summary) == canonical(_json(out/RECEIPT))
                == canonical(_receipt(out, identity)), "副本业务核对与原始报告或快照不符。")
        return True
    except WorkflowError:
        raise
    except INVALID as exc:
        raise WorkflowError("无法核实副本业务断言的执行证据。") from exc


def verify_record(out, summary):
    """Replay raw Vitest evidence against a sealed identity after transient snapshots are gone."""
    fields = ("case", "snapshot_sha256", "neutral", "source_sha256", "config_sha256", "lock_sha256",
              "command", "spec", "spec_sha256", "probe_sha256")
    identity = {k:summary[k] for k in fields}
    require(canonical(summary) == canonical(_json(out/RECEIPT)) == canonical(_receipt(out, identity)),
            "业务核对原始回执发生变化。")
