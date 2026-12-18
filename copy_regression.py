"""Run the approved full Vitest suite on a fresh snapshot of the written copy."""
import json
import os
from pathlib import Path
import subprocess
import tempfile

from archive_job import _data
from common import WorkflowError, canonical, materialize, save, sha, snapshot_digest
import copy_business
import copy_typecheck
from typescript_trace import require
from typescript_vitest import LOCK, PROFILE, prepare

COUNTS = ("executed", "failures", "errors", "skipped")


def _passed(check, count):
    return (check["status"] == "passed" and type(check["exit_code"]) is int and check["exit_code"] == 0
            and all(type(check[k]) is int and check[k] == (count if k == "executed" else 0) for k in COUNTS))


def _approved(files, plan, evidence):
    candidate = evidence["candidate"]
    require(evidence["gate"] is True and plan["profile"] == candidate["profile"] == PROFILE
            and snapshot_digest(files) == candidate["snapshot_sha256"],
            "写回后的项目快照与已批准版本不符。")
    require(sha(files[LOCK][0]) == candidate["lock_sha256"], "写回后的 npm 锁文件与已批准版本不符。")
    command, = plan["commands"]
    require(command == candidate["command"][:-2] and candidate["command"][-2] == "--outputFile"
            and command == ["npm", "--ignore-scripts", "run", command[3], "--", "--reporter=json"],
            "完整回归命令与批准时不符。")
    cases = candidate["cases"]
    require(cases and _passed(candidate, len(cases))
            and all(c["status"] == "passed" and c["source"] in files and c["source"] in plan["test_files"]
                    for c in cases)
            and len({(c["source"], c["class_name"], c["method_name"]) for c in cases}) == len(cases),
            "批准的完整回归缺少可核验的全绿用例清单。")
    return candidate


def _raw_matches(raw, check, plan):
    """The temporary tree is gone on replay. Match report paths against its recorded root."""
    report = json.loads(raw)
    sources = {str(Path(check["cwd"])/name):name for name in plan["test_files"]}
    cases = []
    for suite in report["testResults"]:
        if suite["status"] != "passed" or suite["name"] not in sources or not suite["assertionResults"]:
            return False
        for item in suite["assertionResults"]:
            if item["status"] != "passed" or item.get("failureMessages"):
                return False
            cases.append(dict(source=sources[suite["name"]], class_name=" > ".join(item["ancestorTitles"]),
                              method_name=item["title"], status=item["status"]))
    totals = dict(numTotalTests=len(cases), numPassedTests=len(cases), numFailedTests=0,
                  numPendingTests=0, numTodoTests=0, numFailedTestSuites=0, numPendingTestSuites=0)
    return (report["success"] is True and cases == check["cases"]
            and all(type(report[k]) is int and report[k] == v for k,v in totals.items()))


def _receipt(out, plan, candidate, evidence_id, files):
    data = _data(out/"checks.json")
    check = json.loads(data)
    raw = _data(out/"vitest.json")
    log = _data(out/"check.log")
    require(check["snapshot_sha256"] == candidate["snapshot_sha256"]
            and check["lock_sha256"] == candidate["lock_sha256"] and check["evidence_id"] == evidence_id
            and check["profile"] == PROFILE and check["command"][:-1] == candidate["command"][:-1]
            and check["case_artifact"] == "vitest.json" and check["log"] == "check.log"
            and check["case_artifact_sha256"] == sha(raw), "写回回归的命令、快照或原始报告与回执不符。")
    require(check["cwd"] != candidate["cwd"] and sha(raw) != candidate["case_artifact_sha256"],
            "写回回归必须使用新的执行目录和 Vitest 报告。")
    require(all(type(check[k]) is int and check[k] >= 0 for k in COUNTS), "回归统计无效。")
    approved = candidate["cases"]
    passed = (_passed(check, len(approved)) and sorted(map(canonical, check["cases"])) == sorted(map(canonical, approved))
              and _raw_matches(raw, check, plan))
    summary = {k:check[k] for k in (*COUNTS, "snapshot_sha256", "lock_sha256", "case_artifact_sha256")}
    summary.update(status="passed" if passed else "failed", checks_sha256=sha(data), log_sha256=sha(log))
    if not passed:
        summary["reason"] = "写回后的完整回归未全部通过，或实测用例与已批准清单不一致。"
    if copy_typecheck.enabled(files):
        result = check["typecheck"]
        copy_typecheck.verify(files, out, result)
        summary.update(vitest_status=summary["status"], typecheck=result)
        if result["status"] != "passed":
            summary["status"] = "failed"
            if passed:
                summary["reason"] = "Vitest 全部通过，副本 TypeScript 编译检查未通过。"
    else:
        require("typecheck" not in check, "副本类型检查与项目声明不符。")
    if copy_business.enabled(files) and summary["status"] == "passed":
        require(summary.get("typecheck", {}).get("status") == "passed", "副本业务用例需要通过严格编译。")
        business = check["business"]
        copy_business.verify(files, out/"business", business)
        summary.update(business=business, status=business["status"])
        if business["status"] != "passed":
            summary["reason"] = "常规 Vitest 和编译通过，独立副本业务用例失败。"
    else:
        require("business" not in check, "副本业务用例与项目声明或前置结果不一致。")
    return summary


def run(files, plan, evidence, out):
    """Only the fresh output directory survives. Never run npm in the written project."""
    try:
        candidate = _approved(files, plan, evidence)
        evidence_id = sha(canonical(evidence))
        out = Path(out).absolute()
        require(out.parent.resolve() == out.parent and not os.path.lexists(out), "回归结果目录必须是全新路径。")
        out.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="polyflow-copy-") as folder:
            tmp = Path(folder).resolve()
            runner = prepare(tmp/"dependencies", files, plan)
            work = tmp/"regression"
            materialize(work, files)
            check = runner.run(work, out)
            require(check["cwd"] == str(work) and check == json.loads(_data(out/"checks.json")),
                    "回归执行目录或回执已变化。")
            require(all(_data(work/path) == body and os.access(work/path, os.X_OK) == mode
                        for path,(body,mode) in files.items()), "完整回归期间项目快照发生变化。")
            require(check.get("case_artifact_sha256"), "写回回归未生成 Vitest 报告，请查看 check.log。")
            if copy_typecheck.enabled(files):
                check["typecheck"] = copy_typecheck.run(runner, files, out)
                if (copy_business.enabled(files) and check["typecheck"]["status"] == "passed"
                        and _passed(check, len(candidate["cases"]))):
                    check["business"] = copy_business.run(runner, files, out/"business")
            save(out/"checks.json", dict(check, snapshot_sha256=candidate["snapshot_sha256"], evidence_id=evidence_id))
        return _receipt(out, plan, candidate, evidence_id, files)
    except WorkflowError:
        raise
    except (OSError, ValueError, TypeError, KeyError, IndexError, subprocess.SubprocessError) as exc:
        raise WorkflowError("无法执行或核验写回后的完整回归。") from exc


def verify(files, plan, evidence, out, summary, *, allow_failed=False):
    """Validate a recorded run. Failed reports are evidence for a retry only."""
    try:
        candidate = _approved(files, plan, evidence)
        actual = _receipt(Path(out).absolute(), plan, candidate, sha(canonical(evidence)), files)
        require((allow_failed or actual["status"] == "passed") and canonical(summary) == canonical(actual),
                "写回回归未通过或回执与摘要不一致。")
        return True
    except WorkflowError:
        raise
    except (OSError, ValueError, TypeError, KeyError, IndexError) as exc:
        raise WorkflowError("无法复核写回后的完整回归证据。") from exc
