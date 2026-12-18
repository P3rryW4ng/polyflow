"""Run frozen historical suites through the existing Vitest project adapter."""
from pathlib import Path
from tempfile import TemporaryDirectory

from common import WorkflowError, materialize, read, save, sha, snapshot_digest
from mutation_testing import case_id


def checked_report(folder, snapshot, expected):
    """A Vitest JSON assertionResult identifies an it, not an individual expect."""
    checks = read(folder/"checks.json")
    raw = folder/"vitest.json"
    if not raw.is_file() or sha(raw.read_bytes()) != checks.get("case_artifact_sha256"):
        raise WorkflowError("缺少原始 Vitest 报告，或报告摘要已改变。")
    report = read(raw)
    work = Path(checks["cwd"])
    found = {}
    for suite in report["testResults"]:
        path = Path(suite["name"]).relative_to(work).as_posix()
        for item in suite["assertionResults"]:
            key = (path, " > ".join(item["ancestorTitles"]), item["title"])
            status = item["status"]
            if key not in expected or key in found or status not in ("passed","failed"):
                raise WorkflowError("测试跳过、重复或不属于指定套件。")
            errors = item["failureMessages"]
            if status == "failed":
                if (len(errors) != 1 or not errors[0].startswith("AssertionError: expected ")
                        or f"at {work/path}:" not in errors[0]):
                    raise WorkflowError("无法证明失败来自实际测试断言。")
            elif errors:
                raise WorkflowError("通过项中含错误。")
            found[key] = status
    failed = sorted([list(k) for k,status in found.items() if status == "failed"])
    if (not found or set(found) != expected or len(checks["cases"]) != len(found)
            or {case_id(c):c["status"] for c in checks["cases"]} != found
            or checks["lock_sha256"] != sha(snapshot["package-lock.json"][0])
            or checks["errors"] or checks["skipped"] or report["numPendingTests"] or report["numTodoTests"]
            or checks["executed"] != len(found) or report["numTotalTests"] != len(found)
            or checks["failures"] != len(failed) or report["numFailedTests"] != len(failed)
            or report["numPassedTests"] != len(found)-len(failed)
            or report["success"] != (not failed) or checks["exit_code"] != int(bool(failed))
            or checks["status"] != ("tests_failed" if failed else "passed")):
        raise WorkflowError("Vitest 执行结果与预期集合或证据不匹配。")
    return dict(snapshot=snapshot_digest(snapshot), cases=sorted(map(list,found)), failed=failed,
                vitest_sha256=checks["case_artifact_sha256"], checks_sha256=sha((folder/"checks.json").read_bytes()))


class HistoryRunner:
    def __init__(self, data):
        self.vitest = data["runner"]
        self.settings = data["settings"]

    def run(self, folder, code, tests, expected):
        snapshot = {**self.settings, **code, **tests}
        folder.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix="pf-vitest-") as tmp:
            work = Path(tmp).resolve()/"project"
            materialize(work, snapshot)
            checks = self.vitest.run(work, folder)
            if (checks["cwd"] != str(work) or checks["command"][:-2] != self.vitest.plan["commands"][0]
                    or any((work/p).read_bytes() != body for p,(body,_) in snapshot.items())):
                raise WorkflowError("实际运行目录、命令或受测文件已变化。")
        result = self.replay_measurement(folder, code, tests, expected)
        save(folder/"binding.json", result)
        return result

    def replay_measurement(self, folder, code, tests, expected):
        result = checked_report(folder, {**self.settings, **code, **tests}, expected)
        return dict(result, source=snapshot_digest(code), suite=snapshot_digest(tests))

    def replay(self, folder, code, tests, expected):
        result = self.replay_measurement(folder, code, tests, expected)
        if result != read(folder/"binding.json"):
            raise WorkflowError("重放的源码、测试或执行证据与封存结果不符。")
        return result
