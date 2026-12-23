"""Query the main Gradle project model from a locked, disposable source snapshot."""
from contextlib import contextmanager
from collections import Counter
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
from android_engine import WorkflowError, allowed_edit, git as batch_git
from gradle_runner import execute_sandboxed


INIT_SCRIPT = Path(__file__).resolve().with_name("project_model.init.gradle")
PREFIX = "POLYFLOW_GRADLE_MODEL="
LOCKFILES = ("package-lock.json", "yarn.lock", "pnpm-lock.yaml")
UNIT_TEST = re.compile(r"test(?:[A-Z][A-Za-z0-9]*UnitTest)?")
# The legacy selector sees up to six 220-character snippets per file.
INLINE_MATCH_LIMIT = 32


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


def _catalog_files(repo, base, model):
    """Index only tracked regular files owned by an editable main-build source set."""
    owners = {}
    for project in model["projects"]:
        for kind, roots in _model_sources(project).items():
            for root in roots:
                owners[root] = (project["path"], kind)
    files = {}
    names = set()
    for entry in git(repo, "ls-tree", "-r", "-l", "-z", base).split(b"\0"):
        if not entry.startswith((b"100644 blob ", b"100755 blob ")):
            continue
        info, raw = entry.split(b"\t", 1)
        if not raw.isascii() or not raw.endswith((b".kt", b".java", b".xml")):
            continue
        path = raw.decode("ascii")
        for parent in PurePosixPath(path).parents:
            root = parent.as_posix()
            if root not in owners:
                continue
            name, kind = owners[root]
            role = "developer" if kind == "production" else "tester"
            try:
                if allowed_edit(path, [root], role):
                    if path.casefold() in names:
                        raise DiscoveryError("候选源码存在大小写别名，请先核实模块目录。")
                    names.add(path.casefold())
                    _, _, oid, size = info.split()
                    if int(size) <= 12_000_000:  # Same file limit as android_engine.snapshot.
                        files[path] = (name, kind, oid, int(size))
            except WorkflowError:
                # The Android editor rejects private paths and unsupported names.
                pass
            break
    return files


def _identifiers(text):
    return {t.lower() for t in re.findall(r"\b[A-Za-z][A-Za-z0-9_]{3,95}\b", text, re.ASCII)
            if "_" in t or any(c.isupper() for c in t[1:])}


WORD = re.compile(rb"\b[A-Za-z]\w{3,95}\b")


def _source_batches(files):
    batch, size = [], 0
    for path, (_, _, oid, length) in files.items():
        if batch and (len(batch) >= 1024 or size + length > 8_000_000):
            yield batch
            batch, size = [], 0
        batch.append((path, oid, length))
        size += length
    if batch:
        yield batch


def _read_blobs(repo, files):
    """Batch by validated object ID so special filenames never become pathspecs."""
    for batch in _source_batches(files):
        payload = b"".join(oid + b"\n" for _, oid, _ in batch)
        raw = batch_git(repo, "cat-file", "--batch", data=payload, raw=True)
        offset = 0
        for path, oid, size in batch:
            header = oid + b" blob " + str(size).encode("ascii") + b"\n"
            start = offset + len(header)
            end = start + size
            if not raw.startswith(header, offset) or raw[end:end+1] != b"\n":
                raise DiscoveryError("固定基线中的源码读取结果与目录记录不一致。")
            if b"\0" not in raw[start:min(end, start+8192)]:
                yield path, raw[start:end]
            offset = end + 1
        if offset != len(raw):
            raise DiscoveryError("固定基线的批量源码读取结果包含未请求的数据。")


# A qualified name in acceptance text can refer to a shared extension or type.
# Keep declaration locations separate from keyword hits (including imports).
QUALIFIED = re.compile(r"\b([A-Z]\w{1,80}\??)\.([A-Za-z_]\w{1,80})\b", re.ASCII)
DECL = re.compile(rb"(?m)^[ \t]*(?:(?:public|internal|private|protected|inline|suspend|data|sealed|enum|open|abstract|value|override|final|actual|expect|static)[ \t]+)*"
                  rb"(?:(?:object|class|interface|enum)[ \t]+(\w+)\b|fun[ \t]+(\w+\??\.\w+)[ \t]*\()")


def _catalog_hits(repo, files, text):
    """Collect matching identifiers once per file, never retain lines of source."""
    terms = {t.encode("ascii") for t in _identifiers(text)}
    qualified = QUALIFIED.findall(text)
    targets = {name.encode("ascii") for owner, method in qualified
               for name in (owner.rstrip("?"), owner+"."+method)}
    hits, declarations = {}, []
    if terms or targets:
        for path, content in _read_blobs(repo, files):
            found = terms.intersection(WORD.findall(content.lower()))
            if found:
                hits[path] = {t.decode("ascii") for t in found}
            module, kind = files[path][:2]
            if not targets or kind != "production" or not path.endswith((".kt",".java")):
                continue
            for match in DECL.finditer(content):
                symbol = match[1] or match[2]
                if symbol in targets:
                    declarations.append(dict(module=module, path=path, symbol=symbol.decode("ascii"),
                                             line=content.count(b"\n", 0, match.start())+1))
    return hits, declarations


def build_catalog(repo, base, model, requirement, acceptance, *, bound_paths=()):
    """Local allowlist; only public_catalog's bounded projection goes to a model."""
    catalog, _ = _index(repo, base, model, requirement, acceptance, bound_paths)
    return catalog


def _index(repo, base, model, requirement, acceptance, bound_paths):
    validate_model(model)
    files = _catalog_files(repo, base, model)
    hits, declarations = _catalog_hits(repo, files, "\n".join([requirement, *acceptance]))
    counts = Counter(t for terms in hits.values() for t in terms)
    bound = set(bound_paths)
    modules = {}
    for row in model["projects"]:
        roots = _model_sources(row)
        modules[row["path"]] = dict(module=row["path"], directory=row["directory"],
                                    test_tasks=sorted(row["tests"]), dependencies=sorted(set(row["dependencies"])),
                                    production_roots=roots["production"], test_roots=roots["tests"],
                                    production=[], tests=[], evidence={})

    scores = {}
    for path, (owner, kind, _, _) in files.items():
        # Term frequency counts files, independent of repeated lines and module size.
        # Exact filename and contract bindings win ties over incidental imports.
        stem = PurePosixPath(path).stem.lower()
        terms = sorted(hits.get(path, ()), key=lambda t: (counts[t], t))
        scores[path] = (path in bound, sum(1 / counts[t] for t in terms),
                        stem in terms or stem.removesuffix("test") in terms)
        module = modules[owner]
        module[kind].append(path)
        evidence = (["binding"] if path in bound else []) + terms[:4]
        if evidence:
            module["evidence"][path] = evidence

    def rank(path):
        binding, relevance, named = scores[path]
        return (-binding, -relevance, -named, path)

    def priority(row):
        best = min((rank(paths[0])[:3] for paths in (row["production"], row["tests"]) if paths),
                   default=(0, 0, 0))
        return (*best, row["module"])

    for module in modules.values():
        for kind, count in (("production", "production_count"), ("tests", "test_count")):
            module[kind].sort(key=rank)
            module[count] = len(module[kind])
    catalog = dict(base_commit=base, modules=sorted(modules.values(), key=priority),
                   term_file_counts=dict(sorted(counts.items())), declarations=declarations)
    return catalog, files


def public_catalog(catalog):
    """Keep every module visible, allocating extra examples to stronger matches."""
    modules = catalog["modules"]
    rows = []
    for item in modules:
        row = {k:item[k] for k in ("module", "production_count", "test_count", "test_tasks", "dependencies")}
        row.update(production=[], tests=[], evidence={})
        rows.append(row)

    def size(value):
        return len(json.dumps(value, ensure_ascii=False))

    limit = 80_000
    if size(rows) > limit:
        for row in rows:
            for key in ("dependencies", "test_tasks"):
                row[key+"_count"] = len(row[key])
                row[key] = row[key][:3]
    remaining = limit - size(rows)
    if remaining < 0:
        raise DiscoveryError("模块索引的名称或任务清单超出 80000 字符，请核对 Gradle 模型。")
    for kind, index in (("production", 0), ("tests", 0), ("production", 1),
                        ("production", 2), ("tests", 1), ("production", 3)):
        for item, row in zip(modules, rows):
            if index >= len(item[kind]):
                continue
            path = item[kind][index]
            if index and path not in item["evidence"]:
                continue
            candidate = {**row, kind:row[kind]+[path]}
            if path in item["evidence"]:
                candidate["evidence"] = {**row["evidence"], path:item["evidence"][path]}
            cost = size(candidate) - size(row)
            if cost <= remaining:
                row.update(candidate)
                remaining -= cost
    return rows


def _matches(repo, files, identifiers):
    """Reproduce the small selector's numbered snippets from the same fixed blobs."""
    terms = {term.encode("ascii") for term in identifiers}
    matches = {}
    if not terms:
        return matches
    for path, content in _read_blobs(repo, files):
        lines = []
        for index, line in enumerate(content.splitlines(), 1):
            if not terms.isdisjoint(WORD.findall(line.lower())):
                lines.append((str(index) + ":" + line.decode(errors="replace"))[:220])
                if len(lines) == 6:
                    break
        if lines:
            matches[path] = lines
    return matches


def _selected(selection, options):
    if isinstance(selection, dict):
        option = next((o for o in options if o["module"] == selection.get("module")), None)
        proof, reason = selection.get("evidence_files"), selection.get("reason")
        if (option and isinstance(proof, list) and proof and all(isinstance(p, str) for p in proof)
                and isinstance(reason, str) and reason.strip()
                and set(proof) <= set(option["production"]) | set(option["tests"])):
            return option, proof, reason
    raise DiscoveryError("所选模块缺少实际主构建模型中的源码或测试依据。")


def _inline_scope(projects, roots, tracked, matches, bound_paths, selector):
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
        return _selected(selector(options), options)
    return option, proof, reason


def _scope(repo, base, model, requirement, acceptance, selector, bound_paths, projects, roots):
    # Determine breadth before fetching snippets. Only the callback may ask for
    # code on a broad request; the legacy inline prompt is never materialized.
    catalog, files = _index(repo, base, model, requirement, acceptance, bound_paths)
    rows = catalog["modules"]
    candidates = {p for row in rows for p in row["evidence"]}
    ambiguous = not candidates and sum(bool(row["production"] and row["test_tasks"]) for row in rows) > 1
    layered = getattr(selector, "layered", None)
    if callable(layered) and (len(candidates) > INLINE_MATCH_LIMIT or ambiguous):
        item, proof, reason = _selected(layered(catalog), rows)
        if len(proof) > 12:
            raise DiscoveryError("分层发现的模块依据超过 12 个文件，请缩小选择范围。")
        selected = set(proof)
        option = {"module": item["module"], "production": selected.intersection(item["production"]),
                  "tests": selected.intersection(item["tests"])}
        return files, option, proof, reason
    matches = _matches(repo, {p:files[p] for p in sorted(candidates)}, catalog["term_file_counts"])
    return files, *_inline_scope(projects, roots, files, matches, bound_paths, selector)


def scoped_plan(repo, base, model, requirement, acceptance, selector=None, *, bound_paths=()):
    projects={row["path"]:row for row in model["projects"]}
    roots={path:_model_sources(row) for path,row in projects.items()}
    tracked, option, proof, reason = _scope(repo, base, model, requirement, acceptance, selector,
                                           bound_paths, projects, roots)
    name=option["module"]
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
    signature_files = {p:tracked[p] for p in sorted(focus)[:12] if p.endswith((".kt",".java"))}
    signatures = {path:signature_text(path, content.decode()) for path, content in _read_blobs(repo, signature_files)}
    return {"production_roots":production,"review_production_roots":production,"test_roots":tests,
            "public_files":[],"api_signatures":signatures,"build_files":[build],"modules":[name],
            "dependencies":{project:info["dependencies"] for project,info in projects.items()},
            "tasks":[{"task":name+":"+task,"module":name,"module_dir":row["directory"],"role":"changed"}],
            "rationale":[name+"："+reason,*proof],"model_focus":sorted(focus),
            "model_tests":sorted(option["tests"]),"model_proof":proof,
            "registered_tasks":{name:[name+":"+test for test in row["tests"]]}}
