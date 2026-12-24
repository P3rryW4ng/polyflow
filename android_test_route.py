"""Choose a usable Android unit-test route from the fixed project model and sources."""
from pathlib import Path
import re
import sys

from common import WorkflowError, git, sha

IMPORT = re.compile(r"(?m)^\s*import\s+([\w.*]+)")
INDEPENDENT = ("kotlin.", "java.lang.", "java.util.", "java.math.", "java.time.")


def draft_route(project, sources, changes):
    imports = sorted({name for source in sources.values() for name in IMPORT.findall(source)})
    local = sorted(name for name in imports if not name.startswith(INDEPENDENT))
    roots = project["sources"]
    tests = [p for kind in ("test", "testDebug") for p in roots.get(kind, ())
             if p.endswith(("/java", "/kotlin"))]
    if (len(changes) == 1 and changes[0]["operation"] == "add"
            and next(iter(sources)).endswith(".kt") and not local
            and not any(re.search(r"\b(?:androidx?\.|R\.|BuildConfig\.|[A-Za-z]+Proto\.)", text)
                        for text in sources.values()) and tests):
        return dict(kind="offline-jvm", reason="新增 Kotlin 源码可进入既有离线编译和测试门槛。")
    registered = [task for task in project.get("tests", ())
                  if re.fullmatch(r"test(?:[A-Z][A-Za-z0-9]*UnitTest)?", task)]
    task = ("testDebugUnitTest" if "testDebugUnitTest" in registered and
            set(registered) <= {"testDebugUnitTest","testReleaseUnitTest"} else
            registered[0] if len(registered)==1 else None)
    if not tests or task is None:
        return dict(kind="blocked", reason="原草稿需项目原生测试，主构建模型中缺少可确定的单测任务或测试源码根。")
    return dict(kind="gradle", reason="现有文件改动或源码依赖需要保留项目编译和测试环境。",
                task=project["path"]+":"+task, module=project["path"], module_dir=project["directory"],
                dependencies=[p for p in project.get("dependencies", []) if p != project["path"]],
                imports=imports, production_roots=roots.get("main", []), test_roots=tests,
                requires_device_review=True)


def preflight(repo, base, project, sources, paths, config):
    # Treat existing source and its declared dependencies as the conservative
    # initial footprint. A later draft is classified again using its actual diff.
    route = draft_route(project, sources, [{"operation":"modify"} for _ in paths])
    if route["kind"] != "gradle":
        return route
    try:
        # Reuse the isolated runner's installed toolchain resolver, including
        # the exact wrapper version from the pinned Git object.
        import tempfile
        from adapters.android.gradle_runner import _paths
        from adapters.android.gradle_project import resolve
        with tempfile.TemporaryDirectory(prefix="polyflow-android-preflight-") as temp:
            root = Path(temp)
            name = "gradle/wrapper/gradle-wrapper.properties"
            wrapper = git(repo, "show", f"{base}:{name}", check=False)
            if wrapper.returncode == 0:
                (root/name).parent.mkdir(parents=True)
                (root/name).write_bytes(wrapper.stdout)
            _, _, _, _, distribution = _paths(root, config)
        if sys.platform != "darwin" or not Path("/usr/bin/sandbox-exec").is_file():
            raise WorkflowError("缺少 macOS Gradle 隔离执行器。")
        profile = config.get("android_gradle")
        environment = resolve(repo, base, profile) if profile else None
    except (ValueError, OSError) as exc:
        return {**route, "kind":"blocked", "reason":str(exc)}
    scripts = {}
    for path in ("settings.gradle", "settings.gradle.kts", *(project["directory"] + "/" + name
                  for name in ("build.gradle", "build.gradle.kts"))):
        found = git(repo, "show", f"{base}:{path}", check=False)
        if found.returncode == 0:
            scripts[path] = sha(found.stdout)
    return {**route, "status":"partial", "distribution":distribution.name,
            "build_files":scripts, "registered_environment":environment,
            "limits":"只确认本地单测入口和工具链。依赖编译、外部协议及设备行为按实际结果核对。"}
