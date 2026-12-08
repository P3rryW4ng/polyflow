"""Commit-scoped Android library instrumentation on an already running emulator."""
import hashlib
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import uuid
import xml.etree.ElementTree as ET

from . import android_discovery, gradle_runner


FIXTURE = Path(__file__).with_name("instrumentation.init.gradle").resolve()
RUNNER = "androidx.test.runner.AndroidJUnitRunner"
MODULE = re.compile(r"(?::[a-zA-Z0-9_-][a-zA-Z0-9_.-]*)+")
JVM_NAME = r"[A-Za-z_$][A-Za-z0-9_$]*"
CASE = re.compile(rf"{JVM_NAME}(?:\.{JVM_NAME})+#{JVM_NAME}")
ASSERTION = re.compile(r"(?:^|\W)(?:java\.lang\.AssertionError|(?:org\.junit|junit\.framework)\.(?:ComparisonFailure|AssertionFailedError))(?=[:\s]|$)")


def resolve_target(repo, module, source_paths):
    """Read settings mappings when available; Gradle rechecks the actual directory."""
    repo = Path(repo).resolve()
    settings = next((p for p in (repo / "settings.gradle.kts", repo / "settings.gradle") if p.is_file()), None)
    if settings is None:
        raise ValueError("找不到 Android 根工程的 Gradle settings。")
    try:
        mapping = android_discovery.settings_modules(android_discovery.clean_gradle(settings.read_text()))
    except android_discovery.DiscoveryError:
        # Composite settings may still map the requested module to its normal
        # directory. The installed init script checks projectDir during Gradle.
        mapping = {}
    if module is None:
        owners = set()
        for name in source_paths:
            relative = Path(name)
            if relative.is_absolute() or ".." in relative.parts:
                raise ValueError("源码路径必须位于项目快照中。")
            owner = next((parent for parent in relative.parents if parent != Path(".") and any(
                (repo / parent / f).is_file() for f in ("build.gradle", "build.gradle.kts"))), None)
            if owner is not None:
                owners.add(next((m for m, path in mapping.items() if path == owner.as_posix()),
                                ":" + ":".join(owner.parts)))
        if len(owners) != 1:
            raise ValueError("设备工单需要定位到一个 Android library 模块。")
        module = owners.pop()
    if not isinstance(module, str) or not MODULE.fullmatch(module):
        raise ValueError("模块名必须为 Gradle 模块路径。")
    directory = mapping.get(module, module[1:].replace(":", "/"))
    _module_dir(repo, module, directory)
    return {"module": module, "directory": directory, "variant": "debug"}


def _module_dir(tree, module, directory):
    if not MODULE.fullmatch(module):
        raise ValueError("无效的 Gradle 模块。")
    return gradle_runner._module_dir(tree, {"module_dir": directory}, module + ":testDebugUnitTest")


def _digest(file):
    h = hashlib.sha256()
    with file.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _prepare(tree, target, output):
    tree = Path(tree).resolve()
    output = Path(output).resolve()
    if target["variant"] != "debug" or output.is_relative_to(tree):
        raise ValueError("设备维护的报告须在 Debug 源码快照外。")
    output.mkdir(parents=True, exist_ok=True)
    if any(output.iterdir()):
        raise ValueError("需要空的本轮证据目录。")
    module = _module_dir(tree, target["module"], target["directory"])
    return tree, module, output


def _gradle(tree, module, output, target, tasks, result, *, instrumentation_id=None):
    # Secret values are never read. Projects sometimes declare their private
    # repository only when a credential property exists. A non-secret sentinel
    # lets the offline resolver match the already cached repository identity.
    props = []
    for name in ("settings.gradle.kts", "settings.gradle"):
        source = tree / name
        if source.is_file():
            keys = re.findall(r"""gradleProperty\(\s*['"]([a-zA-Z0-9_.-]+)['"]\s*\)""", source.read_text())
            props.extend("-P" + key + "=polyflow-offline" for key in sorted(set(keys))
                         if key.lower().endswith(("token", "password")))
    props += ["-Ppolyflow.module=" + target["module"], "-Ppolyflow.directory=" + str(module)]
    if instrumentation_id:
        props.append("-Ppolyflow.instrumentationId=" + instrumentation_id)
        test_root = module / "src/androidTest"
        if any("androidx.compose.ui.test" in f.read_text(errors="replace")
               for ext in ("*.java", "*.kt") for f in test_root.rglob(ext)):
            props.append("-Ppolyflow.composeTest=true")
    shutil.copyfile(FIXTURE, output / FIXTURE.name)
    args = ["-I", str(FIXTURE), *props, *tasks]
    result.update(tasks=tasks, module=target["module"], variant=target["variant"], offline=True,
                  isolation="macOS sandbox-exec", fixture_sha256=_digest(FIXTURE))
    exit_code, distribution = gradle_runner.execute_sandboxed(
        tree, {"gradle_timeout_seconds": 1200}, module, args, output / "gradle.log", read_only=(FIXTURE,))
    result.update(gradle_exit=exit_code, gradle_distribution=distribution)
    return exit_code


def _artifacts(output):
    return {f.name: _digest(f) for f in output.iterdir() if f.is_file() and not f.is_symlink()}


def run_regression(tree, target, output):
    tree, module, output = _prepare(tree, target, output)
    result = {"status": "error", "cases": []}
    try:
        task = target["module"] + ":testDebugUnitTest"
        code = _gradle(tree, module, output, target, [task, "--rerun", target["module"] + ":test"], result)
        rows = gradle_runner._logged_tasks(output / "gradle.log")
        cases, _ = gradle_runner._read_results(module / "build/test-results/testDebugUnitTest", output)
        failed = sum(row["status"] == "failed" for row in cases)
        skipped = sum(row["status"] == "skipped" for row in cases)
        outcomes = {row["outcome"] for row in rows if row["path"] == task}
        result.update(count=len(cases), executed=len(cases)-skipped, skipped=skipped, failures=failed,
                      cases=cases, gradle_tasks=rows)
        if code == 0 and len(cases) > skipped and failed == 0 and "EXECUTED" in outcomes:
            result["status"] = "passed"
        elif code != 0 and failed and "FAILED" in outcomes:
            result["status"] = "tests_failed"
        else:
            result["summary"] = "本次 Gradle 未实际执行并通过所选模块的完整单测，请查看 gradle.log。"
    except (OSError, ValueError, ET.ParseError, subprocess.SubprocessError) as error:
        result["summary"] = str(error)
    result["artifacts"] = _artifacts(output)
    return result


def _emulator(adb):
    requested = os.environ.get("ANDROID_SERIAL")
    listed = subprocess.run([adb, "devices"], capture_output=True, text=True, timeout=20, check=True)
    devices = re.findall(r"^(emulator-\d+)\s+device\s*$", listed.stdout, re.M)
    if requested:
        devices = [d for d in devices if d == requested]
    if len(devices) != 1:
        raise ValueError("请启动一台测试模拟器；多台时通过 ANDROID_SERIAL 选择 emulator 编号。")
    device = devices[0]
    def prop(key):
        return subprocess.check_output([adb, "-s", device, "shell", "getprop", key], text=True, timeout=15).strip()
    if prop("ro.kernel.qemu") != "1" or prop("sys.boot_completed") != "1":
        raise ValueError("所选模拟器尚未完成启动。")
    return device, prop("ro.build.version.sdk")


def _cases(log, requested, exit_code):
    completed = {}
    current = {}
    for line in log.splitlines():
        if line.startswith("INSTRUMENTATION_STATUS: "):
            key, _, value = line.removeprefix("INSTRUMENTATION_STATUS: ").partition("=")
            current[key] = value
        elif line.startswith("INSTRUMENTATION_STATUS_CODE: "):
            code = line.removeprefix("INSTRUMENTATION_STATUS_CODE: ").strip()
            if code != "1" and "class" in current and "test" in current:
                case = current["class"] + "#" + current["test"]
                if case in completed:
                    return "error", completed
                detail = current.get("stack", "")[:2000]
                completed[case] = {"status": {"0":"passed", "-1":"failed", "-2":"failed"}.get(code, "skipped"),
                                   "assertion": code in ("-1", "-2") and bool(ASSERTION.search(detail)),
                                   "detail": detail}
            current = {}
    if exit_code or set(requested) != set(completed) or not re.search(r"^INSTRUMENTATION_CODE: -1\s*$", log, re.M):
        return "error", completed
    success = re.search(r"^OK \((\d+) tests?\)\s*$", log, re.M)
    if success and int(success[1]) == len(requested) and all(c["status"] == "passed" for c in completed.values()):
        return "passed", completed
    if "FAILURES!!!" in log and any(c["status"] == "failed" for c in completed.values()):
        return "tests_failed", completed
    return "error", completed


def _capture(args, path, timeout):
    with path.open("wb") as out:
        return subprocess.run(args, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, timeout=timeout).returncode


def _checked_apk(sdk, module, package, output):
    files = list((module / "build/outputs/apk/androidTest/debug").glob("*.apk"))
    if len(files) != 1:
        raise ValueError("需要当前模块唯一的 Debug 仪器测试 APK。")
    apk = files[0]
    if apk.resolve() != apk or not stat.S_ISREG(apk.stat().st_mode):
        raise ValueError("APK 路径必须是受测快照内的普通文件。")
    tools = sorted((p for p in (sdk / "build-tools").glob("*/aapt") if re.fullmatch(r"\d+(\.\d+)+", p.parent.name)),
                   key=lambda p: tuple(int(i) for i in p.parent.name.split(".")))
    if not tools:
        raise ValueError("Android SDK 缺少 aapt。")
    metadata = output / "apk-manifest.log"
    if _capture([tools[-1], "dump", "xmltree", apk, "AndroidManifest.xml"], metadata, 30):
        raise ValueError("无法读取测试 APK 清单。")
    manifest = metadata.read_text(errors="replace")
    section = manifest.partition("E: instrumentation")[2].split("\n    E:", 1)[0]
    name = re.escape(package)
    if (not re.search(r'^\s*A: package="'+name+r'"', manifest, re.M)
            or not re.search(r'android:targetPackage\(0x\w+\)="'+name+r'"', section)
            or not re.search(r'android:name\(0x\w+\)="'+re.escape(RUNNER)+r'"', section)):
        raise ValueError("测试包标识、目标包或 AndroidJUnitRunner 不匹配。")
    return apk


def run_device(tree, target, cases, output):
    tree, module, output = _prepare(tree, target, output)
    result = {"status": "error", "cases": {}}
    installed = False
    try:
        if not cases or len(cases) > 80 or len(set(cases)) != len(cases) or not all(CASE.fullmatch(c) for c in cases):
            raise ValueError("需提供唯一且有效的完整测试类名#方法名。")
        sdk, _, _, _, _ = gradle_runner._paths(tree, {})
        adb = sdk / "platform-tools/adb"
        serial, api = _emulator(adb)
        package = "dev.polyflow.test.j" + uuid.uuid4().hex
        base = [adb, "-s", serial]
        result.update(device=serial, api=api, test_package=package, requested=cases)
        if _gradle(tree, module, output, target, [target["module"] + ":assembleDebugAndroidTest"], result,
                   instrumentation_id=package):
            raise ValueError("设备测试包构建失败，请查看 gradle.log。")
        apk = _checked_apk(sdk, module, package, output)
        result["apk_sha256"] = _digest(apk)
        # Never replace an installed application. Only remove our fresh package.
        if _capture([*base, "install", apk], output / "install.log", 100):
            raise ValueError("模拟器安装测试包失败。")
        installed = True
        log = output / "instrumentation.log"
        code = _capture([*base, "shell", "am", "instrument", "-w", "-r", "-e", "class",
                         ",".join(cases), package + "/" + RUNNER], log, 300)
        result["instrument_exit"] = code
        result["status"], result["cases"] = _cases(log.read_text(errors="replace"), cases, code)
        if result["status"] == "error":
            result["summary"] = "未收到所选用例的完整设备执行结果。"
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        result["summary"] = str(error)
    finally:
        if installed:
            try:
                result["uninstall_exit"] = _capture([*base, "uninstall", package], output / "uninstall.log", 60)
            except (OSError, subprocess.SubprocessError):
                result["uninstall_exit"] = None
            if result["uninstall_exit"] != 0:
                result["test_status"] = result["status"]
                result["status"] = "error"
                cleanup = f"模拟器 {serial} 的本单测试包 {package} 清理失败，请核对该包。"
                result["summary"] = " ".join(filter(None, [result.get("summary"), cleanup]))
    result["artifacts"] = _artifacts(output)
    return result
