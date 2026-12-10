"""Query the main Gradle project model from a locked, disposable source snapshot."""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import tarfile
import tempfile

from android_discovery import DiscoveryError, MODULE_NAME, git, signature_text
from gradle_runner import execute_sandboxed


INIT_SCRIPT = Path(__file__).resolve().with_name("project_model.init.gradle")
PREFIX = "POLYFLOW_GRADLE_MODEL="
LOCKFILES = ("package-lock.json", "yarn.lock", "pnpm-lock.yaml")
UNIT_TEST = re.compile(r"test(?:[A-Z][A-Za-z0-9]*UnitTest)?")


def local_dependency_roots(repo, base):
    """Reuse installed local package trees only when their manifests match the baseline."""
    tracked = git(repo, "ls-tree", "-r", "--name-only", "-z", base).decode().split("\0")
    roots = {Path(name).parent for name in tracked if Path(name).name == "package.json"}
    available = []
    for root in sorted(roots):
        dep = repo / root / "node_modules"
        if not dep.is_dir():
            continue
        if dep.resolve() != dep:
            raise DiscoveryError("本地依赖树须位于隔离副本内，不能是符号链接：" + str(root))
        locks = [root/name for name in LOCKFILES if (root/name).as_posix() in tracked]
        if len(locks) != 1:
            raise DiscoveryError("本地依赖树缺少唯一的已跟踪锁文件：" + str(root))
        for name in (root/"package.json", locks[0]):
            if (repo/name).read_bytes() != git(repo, "show", f"{base}:{name.as_posix()}"):
                raise DiscoveryError("本地依赖树的清单不同于固定基线：" + str(name))
        available.append((root/"node_modules").as_posix())
    return available


def export_baseline(repo, base, target, dependency_roots=(), gradle_environment=None):
    target.mkdir(parents=True, exist_ok=True)
    env = {k:v for k,v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_NO_REPLACE_OBJECTS="1")
    args = ["git","-c","core.hooksPath="+os.devnull,"-C",str(repo),"archive","--format=tar",base]
    with subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env) as proc:
        try:
            with tarfile.open(fileobj=proc.stdout, mode="r|") as contents:
                contents.extractall(target, filter="data")
        except (tarfile.TarError, OSError) as exc:
            proc.kill()
            raise DiscoveryError("无法安全解包 Gradle 的固定基线。") from exc
        if proc.wait(timeout=120):
            raise DiscoveryError("Git 无法导出 Gradle 的固定基线。")
    for relative in dependency_roots:
        source, dest = repo/relative, target/relative
        if source.resolve() != source or not source.is_dir() or dest.exists():
            raise DiscoveryError("本地依赖目录不再匹配 Gradle 快照：" + relative)
        shutil.copytree(source, dest, symlinks=True)
    if gradle_environment:
        from gradle_project import seed
        seed(repo,target,gradle_environment)


def failure_detail(log):
    text = log.read_text(encoding="utf-8", errors="replace")
    _, found, failure = text.partition("* What went wrong:")
    if not found:
        return ""
    lines = failure.split("* Try:", 1)[0].strip().splitlines()
    short = " ".join(l.strip() for l in lines if l.strip())[:420]
    # Avoid echoing URLs, credentials, or shell command arguments from a build.
    redacted = re.sub(r"(?:https?|file)://\S+", "[URL]", short)
    return "" if re.search(r"token|password|secret|credential",redacted,re.I) else redacted


def query_model(repo, base, settings, output):
    dependency_roots = local_dependency_roots(repo, base)
    output.mkdir(parents=True, exist_ok=True)
    log = output/"gradle-model.log"
    try:
        with tempfile.TemporaryDirectory(prefix="polyflow-gradle-model-") as tmp:
            work = Path(tmp).resolve()/"baseline"
            export_baseline(repo,base,work,dependency_roots,settings.get("gradle_environment"))
            code, distribution = execute_sandboxed(
                work, {**settings,"use_installed_toolchains":True,"use_installed_node":bool(dependency_roots),
                       "copied_dependency_roots":dependency_roots}, work,
                ["--init-script",str(INIT_SCRIPT),":help"],log,read_only=(INIT_SCRIPT,))
    except (OSError,ValueError) as error:
        raise DiscoveryError(str(error)) from error
    if code:
        detail = failure_detail(log)
        if code == 71:
            detail = "宿主无法启动 macOS Gradle 沙箱。"
        raise DiscoveryError(
            "离线 Gradle 模型查询失败（退出码 " + str(code) + "）。" +
            (detail or "请查看 gradle-model.log。"))
    with log.open(encoding="utf-8",errors="replace") as stream:
        rows = [line[len(PREFIX):] for line in stream if line.startswith(PREFIX)]
    if len(rows) != 1 or len(rows[0])>2_000_000:
        raise DiscoveryError("Gradle 未返回唯一、完整的主构建模型。")
    try:
        model = json.loads(rows[0])
        validate_model(model)
    except (TypeError,KeyError,ValueError) as error:
        raise DiscoveryError("Gradle 主构建模型无效：" + str(error)) from error
    evidence = {"base_commit":base,"distribution":distribution,"task":":help","offline":True,
                "isolation":"macOS sandbox-exec","local_dependency_roots":dependency_roots,
                "model":model}
    if settings.get("gradle_environment"):
        evidence["gradle_environment"] = settings["gradle_environment"]
    raw=(json.dumps(evidence,ensure_ascii=False,indent=2)+"\n").encode()
    path=output/"gradle-model.json"
    path.write_bytes(raw)
    return model, dependency_roots, hashlib.sha256(raw).hexdigest()


def validate_model(model):
    if not isinstance(model,dict) or set(model)!={"projects","included_builds"}:
        raise ValueError("缺少主构建或复合构建清单。")
    projects=model["projects"]
    if not isinstance(projects,list) or not 1<=len(projects)<=200:
        raise ValueError("主构建模块数量超出支持范围。")
    project_paths=set()
    directories=set()
    for row in projects:
        path, directory = row["path"], row["directory"]
        if not re.fullmatch(MODULE_NAME,path) or path in project_paths:
            raise ValueError("重复或无法识别的模块路径。")
        project_paths.add(path)
        if model_path(directory) in directories:
            raise ValueError("重复的模块目录或目录位于基线之外。")
        directories.add(directory)
        if type(row["android"]) is not bool or not isinstance(row["sources"],dict):
            raise ValueError("模块插件或源码目录字段无效。")
        for roots in row["sources"].values():
            if not isinstance(roots,list):
                raise ValueError("模块源码目录需为数组。")
            for name in roots:
                if name is not None:
                    model_path(name)
        if any(not isinstance(test,str) or not UNIT_TEST.fullmatch(test) for test in row["tests"]):
            raise ValueError("模型中有无法识别的测试任务。")
    if any(set(row["dependencies"])-project_paths for row in projects):
        raise ValueError("模块依赖指向主构建清单以外的项目。")
    for row in model["included_builds"]:
        if not isinstance(row["name"],str) or not row["name"] or not isinstance(row["directory"],str):
            raise ValueError("复合构建位于基线之外。")
        model_path(row["directory"])


def model_path(value):
    if not isinstance(value,str) or not re.fullmatch(r"[A-Za-z0-9_@./+-]+",value):
        raise ValueError("模型目录不是受支持的相对路径。")
    path=PurePosixPath(value)
    if path.is_absolute() or str(path)!=value or not path.parts or any(p.startswith(".") for p in path.parts):
        raise ValueError("模型目录位于基线之外。")
    return value


def choose_test(row):
    """Choose the standard Debug variant or a sole flavored Debug task."""
    tests = row["tests"]
    if not row["android"]:
        if "test" in tests:
            return "test"
    else:
        debug = [t for t in tests if t == "testDebugUnitTest" or t.endswith("DebugUnitTest")]
        if len(debug) == 1:
            return debug[0]
        if len(debug) > 1:
            raise DiscoveryError("模块 " + row["path"] + " 有多个无法唯一定位的 Debug 单测变体：" + "、".join(debug))
    raise DiscoveryError("模块 " + row["path"] + " 没有已注册的 Debug 或 JVM 单测任务。")


def _model_sources(project):
    directory=project["directory"]
    supported=re.compile(re.escape(directory)+r"/src/(main|debug|test|testDebug)/(java|kotlin|res)")
    roots={"production":[],"tests":[]}
    for kind, paths in project["sources"].items():
        for path in paths:
            if path is None or not supported.fullmatch(path):
                continue
            if kind in {"main","debug"}:
                roots["production"].append(path)
            elif kind in {"test","testDebug"} and not path.endswith("/res"):
                roots["tests"].append(path)
    return {key:sorted(set(values)) for key,values in roots.items()}


def _tracked_sources(repo, base):
    tracked = git(repo,"ls-tree","-r","--name-only","-z",base).decode().split("\0")
    return {p for p in tracked if p.endswith((".kt",".java",".xml")) and p.isascii()}


def _matches(repo, base, paths, text):
    # Match distinctive literals already in the actual requirement. Do not infer a Gradle
    # path from a similarly named file in an included build.
    tokens={term for term in re.findall(r"\b[A-Za-z][A-Za-z0-9_]{3,}\b", text)
            if "_" in term or any(char.isupper() for char in term[1:])}
    if not paths or not tokens:
        return {}
    pattern="(^|[^[:alnum:]_])("+"|".join(sorted(tokens))+")([^[:alnum:]_]|$)"
    matches={}
    raw=git(repo,"grep","-I","-i","-l","-z","-E","-e",pattern,base,"--",*paths,allowed=(0,1))
    for ref in sorted(raw.decode().split("\0")):
        if not ref:
            continue
        _, path=ref.split(":",1)
        if not path.endswith((".kt",".java",".xml")):
            continue
        raw_lines=git(repo,"grep","-I","-i","-h","-n","-E","-e",pattern,base,"--",path,allowed=(0,1))
        lines=[line[:220] for line in raw_lines.decode(errors="replace").splitlines()[:6]]
        if lines:
            matches[path]=lines
    return matches


def scoped_plan(repo, base, model, requirement, acceptance, selector=None, *, bound_paths=()):
    tracked=_tracked_sources(repo,base)
    projects={row["path"]:row for row in model["projects"]}
    roots={path:_model_sources(row) for path,row in projects.items()}
    candidate_paths={file for scope in roots.values() for key in ("production","tests") for file in scope[key]}
    matches=_matches(repo, base, sorted(candidate_paths), "\n".join([requirement,*acceptance]))
    options=[]
    for name,row in projects.items():
        scope=roots[name]
        sources={"production":{},"tests":{}}
        for file, lines in matches.items():
            for kind, paths in scope.items():
                if any(file.startswith(path+"/") for path in paths):
                    sources[kind][file]=lines
        for path in bound_paths:
            if path in tracked and any(path.startswith(s+"/") for s in scope["production"]):
                sources["production"].setdefault(path,["coordinator binding"])
        if sources["production"] or sources["tests"]:
            options.append({"module":name,"test_tasks":row["tests"],**sources})
    if not options:
        enabled=[name for name,row in projects.items() if row["tests"] and
                 any(any(file.startswith(p+"/") for file in tracked) for p in roots[name]["production"])]
        if len(enabled)==1:
            options=[{"module":enabled[0],"test_tasks":projects[enabled[0]]["tests"],"production":{},"tests":{}}]
        else:
            raise DiscoveryError("实际 Gradle 模型已取得，但需求未能与唯一主构建模块的源码或测试对应。",
                                 [{"module":name} for name in enabled[:12]])
    if len(options)==1:
        option=options[0]
        name=option["module"]
        proof=sorted(option["tests"] or option["production"])[:4]
        reason="主构建中唯一匹配需求出处或源码标识的模块"
    else:
        if selector is None:
            raise DiscoveryError("实际 Gradle 模型包含多个匹配模块，需要结合源码和测试范围确认。",
                                 [{"module":option["module"]} for option in options[:12]])
        selection=selector(options)
        name=selection["module"]
        option=next((o for o in options if o["module"]==name),None)
        proof=selection["evidence_files"]
        reason=selection["reason"]
        if not option or not proof or not reason.strip() or not set(proof)<=set(option["production"])|set(option["tests"]):
            raise DiscoveryError("所选模块缺少实际主构建模型中的源码或测试依据。")
    row=projects[name]
    task=choose_test(row)
    production=[p for p in roots[name]["production"] if any(f.startswith(p+"/") for f in tracked)]
    tests=roots[name]["tests"]
    if not production or not tests:
        raise DiscoveryError("选定模块的源码或单测目录不符合该适配器的角色投递范围：" + name)
    build=next((p for p in ("settings.gradle","settings.gradle.kts")
                if git(repo,"ls-tree",base,"--",p)),None)
    if build is None:
        raise DiscoveryError("固定基线缺少 Gradle settings。")
    focus=set(option["production"])
    for test in option["tests"]:
        name_hint=Path(test).stem.removesuffix("Test").removesuffix("Tests")
        focus.update(f for f in tracked if Path(f).stem==name_hint and any(f.startswith(p+"/") for p in production))
    signatures = {path:signature_text(path, git(repo,"show",f"{base}:{path}").decode())
                  for path in sorted(focus)[:12] if path.endswith((".kt",".java"))}
    return {"production_roots":production,"review_production_roots":production,"test_roots":tests,
            "public_files":[],"api_signatures":signatures,"build_files":[build],"modules":[name],
            "dependencies":{project:info["dependencies"] for project,info in projects.items()},
            "tasks":[{"task":name+":"+task,"module":name,"module_dir":row["directory"],"role":"changed"}],
            "rationale":[name+"："+reason,*proof],"model_focus":sorted(focus),
            "model_tests":sorted(option["tests"]),"model_proof":proof,
            "registered_tasks":{name:[name+":"+test for test in row["tests"]]}}
