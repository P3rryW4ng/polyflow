"""Run and replay one JVM suite, identifying each test by both class and method."""
from pathlib import Path

import android_kotlin_runner as kotlin
from android_slice import _checks, _json, _require, _verify_execution
from common import WorkflowError


def _check_suite(folder, result, sources, tests, expected, control):
    if result["status"] in ("blocked", "compile_failed"):
        # Preserve the runner's setup/compilation error ahead of any missing-case error.
        _checks(result, [], control=control)
    tools = result["toolchain"]
    _require(result["stage"] == "junit" and tools["gradle"] is False
             and tools["kotlin"] == kotlin.KOTLIN and tools["junit"] == kotlin.JUNIT
             and tools["runner"] == "Kotlin/JVM + JUnitCore" and tools["jvm_target"] == 17
             and tools["isolation"] == "macOS sandbox-exec" and tools["jbr"].startswith("21.")
             and tools["jars"] == {name: digest for _, name, _, digest in kotlin.PINNED},
             "回归工具链与本地离线 Kotlin/JUnit 声明不一致。")
    _verify_execution(folder, result, sources, tests)
    cases = result["cases"]
    _require(expected and len(expected) == len(set(expected))
             and sorted(expected) == sorted(row["name"] for row in cases),
             "回归必须逐项执行完整的类名和方法清单，不能遗漏、新增或重复。")
    _require(all(type(result[key]) is int and result[key] >= 0
                 for key in ("executed", "passed", "failed", "skipped")),
             "JUnit 执行计数无效。")
    if control and result["status"] == "passed":
        raise WorkflowError("错误对照全部通过，用例没有检出预设的错误。")
    if not control and result["status"] == "test_failed":
        errors = [f"{r['name']} {r['failure_type']} {r['reason']}" for r in cases if r["status"] == "failed"]
        raise WorkflowError("候选回归未通过，" + "；".join(errors)[:600])
    # _checks enforces zero skips, exact counts and assertion-only control failures.
    _checks(result, [name.rsplit(".", 1)[-1] for name in expected], control=control)


def verify_suite(folder: Path, sources: dict, tests: dict, expected: list[str], control=False):
    """Validate the stored compiler and JUnit receipts without executing the project."""
    try:
        result = _json(folder / "result.json")
        _check_suite(folder, result, sources, tests, expected, control)
        return result
    except WorkflowError:
        raise
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise WorkflowError("回归回执缺失、损坏或与原始 JUnit 记录不一致。") from exc


def run_suite(folder: Path, sources: dict, tests: dict, expected: list[str], control=False):
    """Keep the unmodified receipts even if the suite fails its gate."""
    try:
        result = kotlin.run(sources, tests, folder)
    except (OSError, ValueError) as exc:
        raise WorkflowError(f"无法创建独立的离线回归记录，{exc}") from exc
    replay = verify_suite(folder, sources, tests, expected, control)
    _require(result == replay, "回归记录与刚完成的执行结果不一致。")
    return replay
