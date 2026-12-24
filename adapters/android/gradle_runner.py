"""Run an allowlisted Android JVM test task in a macOS filesystem sandbox."""
import json
import os
from pathlib import Path
import platform
import re
import shutil
import signal
import stat
import subprocess
import tempfile
import xml.etree.ElementTree as ET


def _quoted(path):
    return json.dumps(str(path), ensure_ascii=False)


def _profile(readable, writable, project_dirs=(), generated=()):
    reads = " ".join("(subpath " + _quoted(p) + ")" for p in readable + writable)
    writes = " ".join("(subpath " + _quoted(p) + ")" for p in writable)
    # Gradle 9 checks W_OK on the project directory itself, including empty
    # parent projects. Keep their source files outside the writable subpaths.
    directory_access = " ".join("(literal " + _quoted(p) + ")" for p in project_dirs)
    generated_access = " ".join("(literal " + _quoted(p) + ")" for p in generated)
    return f"""(version 1)
(deny default)
(import "system.sb")
(allow file-read-metadata)
(allow signal (target self))
(allow process-fork process-exec)
(allow sysctl-read)
(allow file-read* file-map-executable {reads}
    (subpath "/usr/bin") (subpath "/usr/sbin") (subpath "/bin") (subpath "/sbin")
    (subpath "/dev") (literal "/private/etc/hosts") (literal "/private/etc/passwd")
    (literal "/private/etc/localtime") (literal "/private/etc/protocols"))
(allow file-write* {writes} (literal "/dev/null") (subpath "/dev/fd"))
{f"(allow file-write-data {directory_access})" if directory_access else ""}
{f"(allow file-write-data {generated_access})" if generated_access else ""}
(allow network-bind network-inbound (local ip "localhost:*"))
(allow network-outbound (remote ip "localhost:*"))
"""


VERSION_PATTERN = r"[0-9]+(?:\.[0-9]+)+(?:-[A-Za-z0-9]+(?:[.-][A-Za-z0-9]+)*)?"


def _installed_toolchains():
    cache = Path.home()/".gradle/jdks"
    binaries = cache.glob("*/*/Contents/Home/bin/java")
    binaries = [*binaries, *cache.glob("*/Contents/Home/bin/java"), *cache.glob("*/bin/java")]
    return sorted({path.parent.parent.resolve() for path in binaries
                   if path.is_file() and path.resolve().is_relative_to(cache.resolve())})


def _select_gradle(workspace, config, dists):
    required = config.get("gradle_version")
    if required is not None and (not isinstance(required, str) or not re.fullmatch(VERSION_PATTERN, required)):
        raise ValueError("gradle_version 需要是有效版本号，例如 8.13。")
    flavors = ("bin", "all")
    props = workspace / "gradle/wrapper/gradle-wrapper.properties"
    if props.is_file() or (workspace / "gradlew").is_file():
        if not props.is_file():
            raise ValueError("Gradle wrapper 缺少 gradle-wrapper.properties。")
        url = re.search(r"^\s*distributionUrl\s*=\s*(\S+)\s*$", props.read_text(), re.M)
        archive = url[1].split("?", 1)[0].split("#", 1)[0].rsplit("/", 1)[-1] if url else ""
        spec = re.fullmatch(rf"gradle-({VERSION_PATTERN})-(bin|all)\.zip", archive)
        if not spec:
            raise ValueError("无法从 wrapper 的 distributionUrl 确认 Gradle 版本。")
        if required and spec[1] != required:
            raise ValueError(f"项目 wrapper 使用 Gradle {spec[1]}，与 gradle_version={required} 不一致。")
        required, flavors = spec[1], (spec[2],)
    if config.get("gradle_bin"):
        executable = Path(config["gradle_bin"]).resolve()
    else:
        required = required or "8.13"
        found = []
        for flavor in flavors:
            found = sorted((dists / f"gradle-{required}-{flavor}").glob(f"*/gradle-{required}/bin/gradle"))
            if found:
                break
        if not found:
            raise ValueError(f"本机缺少 Gradle {required} 离线发行版，可配置匹配版本的 gradle_bin。")
        executable = found[0].resolve()
    distribution = executable.parent.parent
    launchers = list((distribution / "lib").glob("gradle-launcher-*.jar"))
    if (not executable.is_file() or executable.name != "gradle" or len(launchers) != 1
            or not launchers[0].is_file()):
        raise ValueError("gradle_bin 需要指向含 launcher JAR 的 Gradle 发行版 bin/gradle。")
    version = launchers[0].name.removeprefix("gradle-launcher-").removesuffix(".jar")
    if required and version != required:
        raise ValueError(f"本地 Gradle 发行版版本 {version} 与要求的 {required} 不一致。")
    return executable, distribution


def _paths(workspace, config):
    home = Path.home()
    sdk = Path(config.get("sdk_root") or os.getenv("ANDROID_HOME") or
               os.getenv("ANDROID_SDK_ROOT") or home / "Library/Android/sdk").resolve()
    java = Path(config.get("java_home") or os.getenv("JAVA_HOME") or
                "/Applications/Android Studio.app/Contents/jbr/Contents/Home").resolve()
    modules = Path(config.get("readonly_modules_cache") or home / ".gradle/caches/modules-2").resolve()
    if not (sdk / "platforms").is_dir() or not (java / "bin/java").is_file():
        raise ValueError("缺少 Android SDK 或 JDK，可设置 sdk_root 和 java_home。")
    if modules.name != "modules-2" or not modules.is_dir():
        raise ValueError("请提供离线依赖目录 readonly_modules_cache（目录名应为 modules-2）。")
    executable, distribution = _select_gradle(workspace, config, home / ".gradle/wrapper/dists")
    return sdk, java, modules, executable, distribution


def _read_results(directory, results_dir):
    cases, xml_files = [], []
    if directory.is_symlink() or directory.resolve() != directory:
        raise ValueError("测试输出路径包含符号链接。")
    for xml in sorted(directory.glob("TEST-*.xml")):
        if xml.is_symlink() or not stat.S_ISREG(xml.stat().st_mode) or xml.stat().st_size > 8_000_000:
            raise ValueError("拒绝读取异常测试 XML。")
        contents = xml.read_bytes()
        root = ET.fromstring(contents)
        if root.tag != "testsuite":
            raise ValueError("测试报告根元素应为 testsuite。")
        for case in root.findall("testcase"):
            status = "passed"
            if case.find("skipped") is not None:
                status = "skipped"
            elif case.find("failure") is not None or case.find("error") is not None:
                status = "failed"
            cases.append({"class_name": case.get("classname", ""), "method_name": case.get("name", ""),
                          "status": status})
        dest = results_dir / ("junit-" + str(len(xml_files) + 1) + ".xml")
        dest.write_bytes(contents)
        xml_files.append(dest.name)
    return cases, xml_files


def _module_dir(workspace, config, task):
    project_path = task.rsplit(":", 1)[0]
    mapped = config.get("project_dirs", {}).get(project_path)
    if mapped is not None and config.get("module_dir", mapped) != mapped:
        raise ValueError("module_dir 与 project_dirs 中的此模块路径不一致。")
    directory = config.get("module_dir", mapped or project_path[1:].replace(":", "/"))
    if not isinstance(directory, str) or not directory or Path(directory).is_absolute():
        raise ValueError("模块路径应是相对源码快照的目录。")
    module = workspace / directory
    if ".." in Path(directory).parts or module.resolve() != module or not module.is_dir():
        raise ValueError("模块目录不存在或不在当前快照内。")
    if not any((module / name).is_file() for name in ("build.gradle", "build.gradle.kts")):
        raise ValueError("当前模块目录没有 Gradle 构建文件。")
    return module


def _logged_tasks(log):
    tasks = []
    pattern = re.compile(r"^> Task (:[A-Za-z0-9_.:-]+)(?: (UP-TO-DATE|FROM-CACHE|NO-SOURCE|SKIPPED|FAILED))?$")
    with log.open(encoding="utf-8", errors="replace") as stream:
        for line in stream:
            match = pattern.fullmatch(line.strip())
            if match:
                tasks.append({"path": match[1], "outcome": match[2] or "EXECUTED"})
    return tasks


def execute_sandboxed(workspace, config, module, arguments, log, *, read_only=()):
    """Run controller-constructed Gradle arguments with no host credentials."""
    if platform.system() != "Darwin" or not Path("/usr/bin/sandbox-exec").is_file():
        raise ValueError("此适配器需要 macOS sandbox-exec。")
    sdk, java, deps, executable, distribution = _paths(workspace, config)
    with tempfile.TemporaryDirectory(prefix="android-gradle-") as temporary:
        scratch = Path(temporary).resolve()
        writable = [scratch]
        # Included package builds may update their generated metadata. Allow
        # that only inside the copied dependency trees of this snapshot.
        for relative in config.get("copied_dependency_roots", ()):
            path = workspace/relative
            if (Path(relative).is_absolute() or path.name != "node_modules"
                    or path.resolve() != path or not path.is_relative_to(workspace) or not path.is_dir()):
                raise ValueError("Gradle 本地依赖目录不在隔离快照内。")
            writable.append(path)
        for folder in ("home", "tmp", "gradle-home", "android-home"):
            (scratch / folder).mkdir()
        projects = {workspace, module} | {
            f.parent for pat in ("build.gradle", "build.gradle.kts") for f in workspace.rglob(pat)
        }
        dirs = {parent for project in projects for parent in [project, *project.parents]
                if parent.is_relative_to(workspace)}
        for project in dirs:
            for folder in ("build", ".gradle", ".kotlin"):
                path = project / folder
                if path.is_symlink() or not path.resolve().is_relative_to(workspace):
                    raise ValueError("构建输出目录不在当前快照内。")
                path.mkdir(exist_ok=True)
                writable.append(path)
        toolchains = _installed_toolchains() if config.get("use_installed_toolchains") else []
        node_path = shutil.which("node") if config.get("use_installed_node") else None
        node = Path(node_path) if node_path else None
        # Homebrew's Node executable and its dylibs resolve into versioned
        # tool directories. Grant read access to installed tools, not user config.
        node_tools = [node.resolve().parent.parent] if node else []
        if node and (node.parent.parent/"Cellar").is_dir():
            node_tools.extend((node.parent.parent/"Cellar",node.parent.parent/"opt"))
        if node:
            for name in ("npm", "npx"):
                executable_path = node.parent/name
                if executable_path.is_file():
                    node_tools.append(executable_path.resolve().parent.parent)
        readable = [workspace, sdk, java, deps, distribution, *read_only, *toolchains]
        readable.extend(node_tools)
        if node:
            readable.append(node.parent)
        project = config.get("gradle_environment")
        git_binary = Path(config["android_gradle"]["git_bin"]) if project else None
        if git_binary:
            readable.append(git_binary)
        generated = []
        if project:
            from gradle_project import _checked_file, within

            for name, digest in project["generated_files"].items():
                path = within(workspace, name)
                _checked_file(path, digest, name)
                generated.append(path)
        profile = scratch / "gradle.sb"
        profile.write_text(_profile(readable, writable, sorted(dirs), generated))
        env = {"JAVA_HOME": str(java), "ANDROID_HOME": str(sdk), "ANDROID_SDK_ROOT": str(sdk),
               "ANDROID_USER_HOME": str(scratch / "android-home"), "GRADLE_RO_DEP_CACHE": str(deps.parent),
               "GRADLE_USER_HOME": str(scratch / "gradle-home"), "HOME": str(scratch / "home"),
               "TMPDIR": str(scratch / "tmp"), "LANG": "en_US.UTF-8",
               "PATH": f"{java}/bin:/usr/bin:/bin:/usr/sbin:/sbin",
               "JAVA_TOOL_OPTIONS": f"-Djava.awt.headless=true -Djava.io.tmpdir={scratch}/tmp -Duser.home={scratch}/home -XX:-UsePerfData"}
        if node:
            env.update(PATH=f"{node.parent}:"+env["PATH"],npm_config_offline="true",
                       npm_config_cache=str(scratch/"npm"),npm_config_update_notifier="false",
                       OPENSSL_CONF=os.devnull)
        command = ["/usr/bin/sandbox-exec", "-f", str(profile), str(executable),
                "--offline", "--no-daemon", "--no-build-cache", "--no-configuration-cache", "--console=plain",
                "--max-workers=2", "-Porg.gradle.java.installations.auto-download=false"]
        if toolchains:
            command.append("-Porg.gradle.java.installations.paths="+",".join(map(str,toolchains)))
        if project:
            from gradle_project import sandbox_git

            env.update(PATH=f"{git_binary.parent}:"+env["PATH"],GIT_OPTIONAL_LOCKS="0",GIT_CONFIG_NOSYSTEM="1",
                       GIT_CONFIG_GLOBAL=os.devnull,GIT_ATTR_NOSYSTEM="1",GIT_NO_REPLACE_OBJECTS="1",
                       GIT_ALLOW_PROTOCOL="")
            sandbox_git(command[:3],workspace,git_binary,env,project)
            command.extend("-P"+key+"="+value for key,value in sorted(project["properties"].items()))
        command.extend(arguments)
        if config.get("record_command"):
            log.with_name("gradle-command.json").write_text(json.dumps(command, ensure_ascii=False)+"\n")
        with log.open("wb") as stream:
            proc = subprocess.Popen(command, env=env, cwd=workspace, stdout=stream, stderr=subprocess.STDOUT,
                                    start_new_session=True)
            try:
                return proc.wait(timeout=int(config.get("gradle_timeout_seconds", 240))), distribution.name
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()
                raise ValueError("Gradle 执行超时。")


def run_gradle(workspace, config, results_dir):
    workspace = Path(workspace).resolve()
    results_dir = Path(results_dir).resolve()
    results_dir.mkdir(parents=True, exist_ok=True)
    task = config.get("gradle_task", "")
    result = {"status": "error", "task": task, "exit_code": None, "executed": 0,
              "skipped": 0, "failures": 0, "cases": [], "xml_files": [], "gradle_tasks": [],
              "evidence": "gradle.json"}
    try:
        if platform.system() != "Darwin" or not Path("/usr/bin/sandbox-exec").exists():
            raise ValueError("此适配器使用 macOS sandbox-exec。其他平台请接入具有独立文件系统的 Gradle runner。")
        if not re.fullmatch(r"(?::[A-Za-z0-9_.-]+)+:test(?:[A-Za-z0-9]*UnitTest)?", task):
            raise ValueError("gradle_task 需要是模块限定的 Android 本地单测或 JVM test 任务。")
        module = _module_dir(workspace, config, task)
        result["module_dir"] = str(module.relative_to(workspace))
        report_dir = module / "build/test-results" / task.rsplit(":", 1)[-1]
        if report_dir.exists() or report_dir.is_symlink():
            raise ValueError("需要全新的源码快照及存在的 Gradle 模块。")
        log = results_dir / "gradle.log"
        result["exit_code"], result["gradle_distribution"] = execute_sandboxed(
            workspace, config, module, ["--rerun-tasks", task], log)
        result["offline"] = True
        if config.get("gradle_environment"):
            result["gradle_environment"] = config["gradle_environment"]
        result["log"] = log.name
        result["gradle_tasks"] = _logged_tasks(log)
        outcomes = {t["outcome"] for t in result["gradle_tasks"] if t["path"] == task}
        cases, xml_files = _read_results(report_dir, results_dir)
        skipped = sum(c["status"] == "skipped" for c in cases)
        failed = sum(c["status"] == "failed" for c in cases)
        executed = len(cases) - skipped
        status = "error"
        if result["exit_code"] == 0 and executed and not failed and "EXECUTED" in outcomes:
            status = "passed"
        elif result["exit_code"] != 0 and failed and "FAILED" in outcomes:
            status = "tests_failed"
        result.update(status=status, cases=cases, skipped=skipped, failures=failed, executed=executed,
                      xml_files=xml_files, isolation="macOS sandbox-exec")
        if status == "error":
            if result["exit_code"] == 71:
                result["summary"] = "宿主未能启动 Gradle 文件沙箱，请在支持 sandbox-exec 的环境运行。"
            elif outcomes & {"NO-SOURCE", "SKIPPED"}:
                result["summary"] = "选定的 Gradle 任务没有执行测试用例（NO-SOURCE 或 SKIPPED）。"
            else:
                result["summary"] = "Gradle 未产出可验收的本次测试结果，请检查 gradle.log。"
    except (ValueError, TypeError, OSError, ET.ParseError) as error:
        result["summary"] = str(error)
    (results_dir / "gradle.json").write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n")
    return result
