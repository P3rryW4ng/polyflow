"""Exercise a caller and its Kotlin/JVM library as distinct, offline modules."""
from pathlib import Path
import tempfile
import time

import android_kotlin_runner as kotlin
from android_slice import _checks, _digest, _json, _require
from common import WorkflowError, canonical, save


# Production targets have no friends. Test targets see their own internal APIs,
# but not the other module's internals or tests. Only JUnit sees every output.
# Each value is (ordinary dependencies, test's own module).
TARGETS = {
    "library": ((), None),
    "consumer": (("library",), None),
    "library_tests": ((), "library"),
    "consumer_tests": (("library",), "consumer"),
}


def _inputs(library, consumer, library_tests, consumer_tests):
    groups = dict(library=library, consumer=consumer, library_tests=library_tests, consumer_tests=consumer_tests)
    _require(all(isinstance(g, dict) and (g or name == "library_tests") for name, g in groups.items()),
             "请提供两个模块的源码和调用方测试。")
    sources = {**library, **consumer}
    tests = {**library_tests, **consumer_tests}
    _require(len(sources)+len(tests) == sum(map(len, groups.values())), "模块间输入文件重名。")
    kotlin._validate(sources, tests)
    return ({name: files for name, files in groups.items() if files},
            dict(inputs={name: _digest(group) for name, group in groups.items()},
                 sources_sha256=_digest(sources), tests_sha256=_digest(tests)))


def _test_classes(classes):
    all_names = [name.casefold() for names in classes.values() for name in names]
    _require(len(all_names) == len(set(all_names)) and "polyflowjunit" not in all_names,
             "跨模块生产或测试代码存在同名 JVM 类，不能用类路径顺序覆盖。")
    return sorted(name for target, names in classes.items() if TARGETS[target][1] for name in names)


def _execute(folder, groups, result):
    java, jbr, jars = kotlin._tools()
    result["toolchain"] = kotlin._toolchain(jbr)
    classes = {}
    with tempfile.TemporaryDirectory(prefix="work-", dir=folder) as scratch:
        work = Path(scratch)
        for stage, files in groups.items():
            result["stage"] = stage
            deps, friend = TARGETS[stage]
            code, output = kotlin._compile(work, java, jars, files, tests=bool(friend),
                                           module=stage, depends=deps, friend=friend)
            root = work / stage
            classes[stage] = sorted(".".join(p.relative_to(root).with_suffix("").parts)
                                    for p in root.rglob("*.class"))
            record = dict(exit_code=code, output=output, classes=classes[stage],
                          input_sha256=result["inputs"][stage], dependencies=list(deps),
                          friend=friend, toolchain_sha256=_digest(result["toolchain"]))
            save(folder/(stage+".json"), record)
            result["records"][stage] = _digest(record)
            if code:
                result.update(status="compile_failed" if code == 1 else "blocked",
                              reason=output[:3000] or "Kotlin 编译器异常退出。")
                return
        names = _test_classes(classes)
        result["stage"] = "junit"
        code, output = kotlin._launch(work, java, jars, [work/name for name in groups], names)
        raw = dict(exit_code=code, output=output)
        save(folder/"junit.json", raw)
        result["records"]["junit"] = _digest(raw)
        kotlin._record_cases(result, code, output)


def _verify(folder, result, groups, binding, expected, control):
    if result["status"] in ("blocked", "compile_failed"):
        _checks(result, [], control=control)
    _require(all(result[k] == v for k, v in binding.items()), "跨模块编译输入已变化。")
    tools = result["toolchain"]
    _require(tools["jbr"].startswith("21.") and canonical(tools) == canonical(kotlin._toolchain(tools["jbr"])),
             "跨模块回归工具链与声明不一致。")
    _require(result["stage"] == "junit" and set(result["records"]) == {*groups, "junit"},
             "缺少跨模块编译或 JUnit 记录。")
    classes = {}
    for stage in groups:
        record = _json(folder/(stage+".json"))
        deps, friend = TARGETS[stage]
        _require(_digest(record) == result["records"][stage] and type(record["exit_code"]) is int
                 and record["exit_code"] == 0 and record["input_sha256"] == binding["inputs"][stage]
                 and record["friend"] == friend and record["dependencies"] == list(deps)
                 and record["toolchain_sha256"] == _digest(tools),
                 f"{stage} 模块编译记录不一致。")
        classes[stage] = record["classes"]
    test_classes = _test_classes(classes)
    raw = _json(folder/"junit.json")
    _require(type(raw["exit_code"]) is int and _digest(raw) == result["records"]["junit"]
             and kotlin._cases(raw["exit_code"], raw["output"]) == result["cases"],
             "JUnit 原始记录不一致。")
    rows = result["cases"]
    seen = {row["class_name"] for row in rows}
    _require(seen.issubset(test_classes) and all(seen.intersection(classes[stage])
             for stage in classes if TARGETS[stage][1]), "必须实际执行每个有测试的模块。")
    _require(expected and len(set(expected)) == len(expected)
             and sorted(expected) == sorted(row["name"] for row in rows),
             "回归必须逐项执行完整的类名和方法清单，不能遗漏、新增或重复。")
    _require(all(type(result[key]) is int and result[key] >= 0
                 for key in ("executed", "passed", "failed", "skipped", "elapsed_ms")), "执行计数无效。")
    failed = [r for r in rows if r["status"] == "failed"]
    if control:
        _require(failed, "错误对照全部通过，用例没有检出预设的错误。")
        _require(all(r["class_name"] in classes["consumer_tests"] for r in failed),
                 "错误对照只能由调用方测试检出，共享库测试必须继续通过。")
    elif failed:
        raise WorkflowError("候选回归未通过，" + "；".join(
            f"{r['name']} {r['failure_type']} {r['reason']}" for r in failed)[:600])
    _checks(result, [name.rsplit(".", 1)[-1] for name in expected], control=control)


def verify_suite(folder, library, consumer, library_tests, consumer_tests, expected, *, control=False):
    """Reconcile the saved evidence without invoking Java or loading project files."""
    try:
        folder = Path(folder)
        groups, binding = _inputs(library, consumer, library_tests, consumer_tests)
        result = _json(folder/"result.json")
        _verify(folder, result, groups, binding, expected, control)
        return result
    except WorkflowError:
        raise
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError) as exc:
        raise WorkflowError("跨模块回归回执缺失、损坏或与原始记录不一致。") from exc


def run_suite(folder, library, consumer, library_tests, consumer_tests, expected, *, control=False):
    """Save every attempt, including blocked compilation and failed assertions."""
    try:
        folder = Path(folder).absolute()
        _require(folder.resolve() == folder and (not folder.exists() or not any(folder.iterdir())),
                 "跨模块检查需要独立、空白且无链接的证据目录。")
        folder.mkdir(parents=True, exist_ok=True)
        started = time.monotonic()
        result = dict(status="blocked", stage="setup", executed=0, passed=0, failed=0, skipped=0,
                      records={}, cases=[])
        try:
            groups, binding = _inputs(library, consumer, library_tests, consumer_tests)
            result.update(binding)
            _execute(folder, groups, result)
        except Exception as exc:
            result.update(status="blocked", reason=str(exc)[:3000] or "离线执行器异常退出。")
        result["elapsed_ms"] = round((time.monotonic()-started)*1000)
        save(folder/"result.json", result)
    except WorkflowError:
        raise
    except (OSError, ValueError, TypeError, RuntimeError) as exc:
        raise WorkflowError(f"无法创建独立的跨模块回归记录，{exc}") from exc
    replay = verify_suite(folder, library, consumer, library_tests, consumer_tests, expected, control=control)
    _require(canonical(result) == canonical(replay), "跨模块回归记录与刚完成的执行结果不一致。")
    return replay
