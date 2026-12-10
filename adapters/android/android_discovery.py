"""Discover standard Android Gradle modules at an immutable Git revision."""
from collections import defaultdict
from pathlib import PurePosixPath
import os
import re
import subprocess
import tomllib


class DiscoveryError(ValueError):
    def __init__(self, message, candidates=None):
        super().__init__(message)
        self.candidates = candidates or []

    @property
    def public_message(self):
        return str(self)


class StaticModelUnavailable(DiscoveryError):
    """The build needs a sandboxed Gradle model instead of static parsing."""


PUBLIC_DOCS = ("PUBLIC-API.md", "CONTRACT.md", "API.md", "README.md", "AGENTS.md")
CODE = {".java", ".kt"}
GRADLE_NAMES = ("build.gradle", "build.gradle.kts")
QUOTED = r"""(?:'[^'\r\n]*'|"[^"\r\n]*")"""
MODULE_NAME = r":[A-Za-z0-9_-]+(?::[A-Za-z0-9_-]+)*"
COMMENT_OR_STRING = re.compile(r"""("(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')|/\*.*?\*/|//[^\n]*""", re.S)
GENERIC = set("android gradle implementation test tests java kotlin layout text view string number title class object fun public display input output change value return count visible update existing project module resource xml".split())
GENERIC_ZH = set("需求 功能 可以 需要 支持 开发 实现 组件 修改 更改 进行 测试 验收 应该 不再 使用 原有 保持 正常 场景 显示 内容".split())


def fail(reason):
    raise DiscoveryError(reason)


def git(repo, *args, allowed=(0,)):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_OPTIONAL_LOCKS="0",
               GIT_NO_REPLACE_OBJECTS="1")
    r = subprocess.run(["git", "-c", "core.hooksPath="+os.devnull, "-c", "core.fsmonitor=false",
                        "-C", str(repo), *args], env=env, capture_output=True, timeout=60)
    if r.returncode not in allowed:
        fail("Git 无法读取项目基线，请核对提交和仓库。")
    return r.stdout


def clean_gradle(text):
    return COMMENT_OR_STRING.sub(lambda m: m.group(1) or ("\n" * m.group().count("\n") + " "), text)


def relative_dir(path):
    parts = PurePosixPath(path)
    if not parts.parts or parts.is_absolute() or str(parts) != path or any(
            s.startswith(".") or not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*", s) for s in parts.parts):
        fail("模块路径必须是仓库内普通相对目录。")
    return path


def settings_modules(script):
    if re.search(r"\b(includeBuild|includeFlat|buildFileName|settingsEvaluated|beforeProject)\b", script):
        raise StaticModelUnavailable("settings 含复合构建或自定义模块配置，需要查询 Gradle 模型。")
    # Conditions that merely select public repositories cannot change project ownership.
    for keyword in ("dependencyResolutionManagement", "pluginManagement"):
        body = blocks(script, keyword)
        if body and not re.search(r"\b(?:include|projectDir|apply|evaluate)\b", body):
            script = script.replace(body, " ", 1)
    if re.search(r"\b(?:if|for|while)\s*\(|\.each\s*\{|\bapply\s*(?:from|\()", script):
        fail("settings 含条件或脚本生成的模块，当前无法安全确定模块清单。")
    result = {}
    for hit in re.finditer(r"\binclude\b", script):
        tail = script[hit.end():].lstrip(" \t")
        block = re.match(r"\(([^()]*)\)", tail, re.S) if tail.startswith("(") else re.match(
            rf"({QUOTED}(?:\s*,\s*{QUOTED})*)", tail)
        if not block:
            fail("settings 中存在动态 include，当前无法确定完整模块范围。")
        args = block.group(1)
        if re.fullmatch(rf"\s*{QUOTED}(?:\s*,\s*{QUOTED})*\s*,?\s*", args) is None:
            fail("include 需要可静态识别的模块名。")
        rest = tail[block.end():].split("\n", 1)[0].strip()
        if rest and not rest.startswith((";", "}")):
            fail("include 后存在动态表达式，请核对 settings。")
        for token in re.findall(QUOTED, args):
            name = token[1:-1]
            if not re.fullmatch(MODULE_NAME, name):
                fail("include 中的模块名需要使用字面量 Gradle 路径。")
            result[name] = name[1:].replace(":", "/")
    mapping = re.compile(rf"project\s*\(\s*({QUOTED})\s*\)\s*\.\s*projectDir\s*=\s*"
                         rf"(?:file\s*\(\s*({QUOTED})\s*\)|(?:new\s+)?File\s*\(\s*"
                         rf"(?:rootDir|settingsDir)\s*,\s*({QUOTED})\s*\)|rootDir\.resolve\(\s*({QUOTED})\s*\))")
    mapped = set()
    for m in mapping.finditer(script):
        module = m.group(1)[1:-1]
        if module not in result or module in mapped:
            fail("发现未声明或重复的 projectDir 模块映射。")
        mapped.add(module)
        result[module] = relative_dir(next(v for v in m.groups()[1:] if v)[1:-1])
        if script[m.end():].split("\n", 1)[0].strip().strip(";").strip():
            fail("projectDir 含动态路径表达式。")
    if len(mapped) != len(re.findall(r"\bprojectDir\s*=", script)):
        fail("projectDir 使用了未支持的动态映射。")
    if len(set(result.values())) != len(result):
        fail("多个 Gradle 模块映射到同一目录。")
    if not result:
        fail("未发现已声明的子模块；当前适配器要求标准多模块 settings。")
    return result


def choose_file(files, options, label, required=True):
    found = [p for p in options if p in files]
    if len(found) == 1:
        return found[0]
    if found or required:
        fail(label+" 需要唯一的 Groovy 或 Kotlin DSL 文件。")
    return None


def blocks(text, start):
    """Read a literal Gradle braced block, skipping braces within quoted strings."""
    left = re.search(r"\b"+start+r"\s*\{", text)
    if not left:
        return ""
    body = text[left.end():]
    depth = 1
    for token in re.finditer(QUOTED + r"|[{}]", body):
        if token.group() == "{":
            depth += 1
        elif token.group() == "}":
            depth -= 1
        if not depth:
            return body[:token.start()]
    fail("Gradle 脚本的花括号无法解析。")


def alias_key(value):
    return re.sub(r"[-_.]+", ".", value).casefold()


def project_deps(script, names):
    deps = set()
    accessor = {}
    for mod in names:
        key = ".".join(re.sub(r"[-_]([a-zA-Z])", lambda m: m[1].upper(), seg)
                       for seg in mod[1:].split(":"))
        accessor[key] = mod
    if "dependencies" in script:
        block = blocks(script, "dependencies")
        if re.search(r"\b(?:add|addProvider|withDependencies)\s*\(|\b(?:files|fileTree)\s*\(", block):
            fail("依赖声明含动态配置或本地文件集，当前无法确认完整构建输入。")
        for item in re.finditer(r"\b(?:[A-Za-z0-9_]*(?:Implementation|CompileOnly|RuntimeOnly|Api)|"
                                r"implementation|compileOnly|runtimeOnly|api|annotationProcessor|ksp|kapt)\b\s*\(?\s*"
                                r"([^\s{)};][^\n;}]{0,400})", block):
            expression = item[1]
            if not re.match(r"""["']|(?:projects|libs)\.|(?:project|platform|enforcedPlatform|testFixtures|kotlin)\s*\(""",
                            expression):
                fail("依赖使用了间接表达式，当前无法确认模块关系。请提供可验证的 Gradle 模型。")
    for m in re.finditer(r"(?<![\w.])project\s*\(", script):
        literal = re.match(rf"\s*(?:path\s*[:=]\s*)?({QUOTED})\s*\)", script[m.end():])
        if not literal or literal.group(1)[1:-1] not in names:
            fail("发现动态或未注册的 project 依赖，请先核对 Gradle 依赖图。")
        deps.add(literal.group(1)[1:-1])
    for m in re.finditer(r"\bprojects\.([A-Za-z0-9_.]+)", script):
        name = accessor.get(m.group(1))
        if not name:
            fail("无法识别类型安全的 project 依赖。")
        deps.add(name)
    return deps


def module_kind(script, catalog):
    ids = set(re.findall(r"""(?:\bid\s*\(?\s*|apply\s+plugin\s*:\s*)['"]([A-Za-z0-9_.-]+)['"]""", script))
    for alias in re.findall(r"\balias\s*\(\s*libs\.plugins\.([\w.]+)\s*\)", script):
        item = catalog.get(alias_key(alias))
        if not item:
            fail("版本目录中的插件别名无法解析："+alias)
        ids.add(item)
    allowed = {"com.android.application", "com.android.library", "org.jetbrains.kotlin.android", "kotlin-android",
               "org.jetbrains.kotlin.jvm", "org.jetbrains.kotlin.plugin.compose", "org.jetbrains.kotlin.plugin.serialization",
               "org.jetbrains.kotlin.kapt", "kotlin-kapt", "java", "java-library", "jacoco"}
    if ids - allowed:
        raise StaticModelUnavailable("约定插件需要 Gradle 模型确认依赖与变体。")
    if ids & {"com.android.application", "com.android.library"}:
        return "android"
    plugin_block = blocks(script, "plugins")
    if ids & {"org.jetbrains.kotlin.jvm", "java", "java-library"} or re.search(
            r'\bjava\s*-\s*library|\x60java-library\x60|(?:^|[;\s])java(?:[;\s]|$)|kotlin\(\s*"jvm"\s*\)', plugin_block):
        return "jvm"
    raise StaticModelUnavailable("无法静态确认约定插件的模块变体和测试任务。")


def semantic_evidence(text, docs):
    """Longest non-overlapping unique Chinese fragments and distinctive exact English terms."""
    english = {s.casefold() for s in re.findall(r"[A-Za-z_][A-Za-z0-9_]{2,}", text)} - GENERIC
    runs = re.findall(r"[\u3400-\u9fff]+", text)
    chunks = {run[i:i+n] for run in runs for n in range(2, min(9, len(run))+1)
              for i in range(len(run)-n+1)} - GENERIC_ZH
    document_terms = {name: set(re.findall(r"[a-z_][a-z0-9_]{2,}", value.casefold())) for name, value in docs.items()}
    unique, shared = defaultdict(list), defaultdict(list)
    for term in english | chunks:
        is_english = term in english
        owners = [name for name, content in docs.items()
                  if (term in document_terms[name] if is_english else term in content)]
        if len(owners) == 1:
            unique[owners[0]].append(term)
        elif len(owners) > 1 and not is_english and len(term) >= 4:
            for owner in owners:
                shared[owner].append(term)
    out = {}
    for name, terms in unique.items():
        # Overlapping n-grams in a single word count as one clue.
        ordered = sorted(terms, key=lambda s: (-len(s), s))
        kept = []
        for word in ordered:
            if any(word in known or
                   (word not in english and any(word[:n]==known[-n:] or known[:n]==word[-n:]
                                                 for n in range(2, min(len(word),len(known)))))
                   for known in kept):
                continue
            kept.append(word)
        chinese = [w for w in kept if w not in english]
        words = [w for w in kept if w in english]
        common = sorted(shared[name], key=lambda w: (-len(w), w))
        # A shared product phrase plus a separate distinguishing term can locate
        # a role within that product (e.g. two modules with the same domain name).
        distinct_in_context = any(all(word not in phrase for phrase in common) for word in kept)
        if common and distinct_in_context:
            kept.append("共同业务词 " + common[0])
        if any(len(w)>=4 for w in chinese) or sum(map(len, chinese)) >= 5 or len(words)>=2 or (common and distinct_in_context):
            out[name] = kept[:5]
    return out


def choose_modules(requirement, acceptance, directories, source_index, docs, *, bound_paths=()):
    text = "\n".join([requirement, *acceptance])
    explicit = []
    for name, directory in directories.items():
        if re.search(r"(?<![\w:])"+re.escape(name)+r"(?![\w:-])",text,re.ASCII) or directory+"/" in text:
            explicit.append(name)
    if any(name not in directories for name in re.findall(r"(?<![A-Za-z0-9_:])(:[A-Za-z0-9_-]+(?::[A-Za-z0-9_-]+)+)", text)):
        fail("需求提到未在 settings 中注册的模块，请核对该 Gradle 路径。")
    by_symbol = defaultdict(set)
    wanted = {t.casefold() for t in re.findall(r"[A-Za-z_][A-Za-z0-9_]{2,}",text)} - GENERIC
    for mod, symbols in source_index.items():
        for symbol in symbols & wanted:
            by_symbol[symbol].add(mod)
    reasons = defaultdict(list)
    for name in explicit:
        reasons[name].append("需求明确指定此 Gradle 模块或目录")
    for symbol, owners in by_symbol.items():
        if len(owners)==1:
            reasons[next(iter(owners))].append("源码或资源标识 "+symbol)
    for mod, words in semantic_evidence(text, docs).items():
        reasons[mod].append("模块公开文档中的特有表述 "+ "、".join(words))
    if not reasons and len(directories)==1 and not re.search(r"(?<![\w:]):[A-Za-z0-9_-]", text):
        from android_context import navigation_request
        if navigation_request(requirement):
            reasons[next(iter(directories))].append("唯一已注册的业务模块，继续按导航入口定位源码")
    if not reasons:
        # A symbol path belongs to its deepest enclosing Gradle module.
        for bound in bound_paths:
            path = PurePosixPath(bound)
            owners = [name for name, directory in directories.items() if path.is_relative_to(directory)]
            if owners:
                owner = max(owners, key=lambda name: len(PurePosixPath(directories[name]).parts))
                reasons[owner].append("已绑定公开符号的所属模块 " + bound)
    if not reasons:
        candidates = sorted({m for owners in by_symbol.values() for m in owners}) or sorted(directories)
        options = [{"module": n, "symbols": sorted(source_index[n] - {"androidmanifest"})[:8]}
                   for n in candidates[:12]]
        raise DiscoveryError("需求未能唯一定位修改范围。请根据已跟踪的类名、布局名或公开接口确认目标模块。", options)
    if len(reasons)>6:
        fail("需求命中了过多模块，请明确本次实际需要修改的功能。")
    return sorted(reasons), [name+"："+ "；".join(sorted(reasons[name])) for name in sorted(reasons)]


def closure(seeds, edges):
    result, todo = set(seeds), list(seeds)
    while todo:
        for dest in edges.get(todo.pop(), ()):
            if dest not in result:
                result.add(dest)
                todo.append(dest)
    return result


def discover(repo, base, requirement, acceptance, *, bound_paths=()):
    if not isinstance(base,str) or not re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", base):
        fail("模块发现需要已解析的 Git 提交编号。")
    rows = git(repo,"ls-tree","-r","-l","-z",base).split(b"\0")
    files = {}
    for row in rows:
        if row:
            meta, path = row.split(b"\t",1)
            mode, kind, oid, size = meta.split()
            files[path.decode()] = (mode,kind,oid.decode(),int(size) if size!=b"-" else 0)

    def read(path, limit=512_000):
        mode, kind, oid, size = files[path]
        if mode not in (b"100644",b"100755") or kind!=b"blob" or size>limit:
            fail("配置或索引文件类型、大小超出支持范围："+path)
        try:
            return git(repo,"cat-file","blob",oid).decode("utf-8")
        except UnicodeDecodeError:
            fail("项目配置或代码文件须为 UTF-8："+path)

    settings = choose_file(files, ("settings.gradle","settings.gradle.kts"), "settings")
    dirs = settings_modules(clean_gradle(read(settings)))
    # Gradle also creates parent projects for nested includes. Plain aggregators
    # need no test task, but a parent with a build script is a real project.
    for module in list(dirs):
        parts = module[1:].split(":")
        for n in range(1, len(parts)):
            ancestor = ":" + ":".join(parts[:n])
            path = "/".join(parts[:n])
            if ancestor not in dirs and any(path + "/" + f in files for f in GRADLE_NAMES):
                dirs[ancestor] = path
    descriptors, dependencies, types, scripts, doc_paths = {}, {}, {}, {}, {}
    symbol_index, docs = {}, {}
    catalog = {}
    if "gradle/libs.versions.toml" in files:
        try:
            plugins = tomllib.loads(read("gradle/libs.versions.toml")).get("plugins", {})
            catalog = {alias_key(k): v["id"] if isinstance(v, dict) else v.split(":")[0]
                       for k, v in plugins.items()}
        except (ValueError, KeyError, AttributeError):
            fail("版本目录插件配置无法解析。")
    names = set(dirs)
    root_build = choose_file(files, GRADLE_NAMES, "根构建脚本", False)
    if root_build:
        root_script = clean_gradle(read(root_build))
        if re.search(r"\bproject\s*\(|\bapply\s*(?:from|\(\s*from)|\bevaluationDependsOn\b", root_script):
            fail("根脚本动态修改或引用子项目，无法从模块声明确认构建关系。")
        for keyword in ("allprojects", "subprojects"):
            body = blocks(root_script, keyword)
            if re.search(r"\b(dependencies|apply|project|android|plugins|afterEvaluate)\b", body):
                fail("根脚本动态修改子模块构建，请通过受控 Gradle 模型接入该项目。")
    if any(p.startswith("buildSrc/") for p in files):
        raise StaticModelUnavailable("包含 buildSrc 的工程需要查询 Gradle 模型。")
    text = "\n".join([requirement, *acceptance])
    query_tokens = {t.casefold() for t in re.findall(r"[A-Za-z_][A-Za-z0-9_]{2,}", text)} - GENERIC
    for name, directory in dirs.items():
        descriptor = choose_file(files, [directory + "/" + f for f in GRADLE_NAMES], name + " 构建描述", False)
        if not descriptor:
            if any(p.startswith(directory+"/src/") for p in files):
                fail("有源文件的模块缺少可识别的构建描述："+name)
            continue
        descriptors[name] = descriptor
        script = clean_gradle(read(descriptor))
        if re.search(r"apply\s*(?:from\s*[:=]|\(\s*from\s*=)|\b(?:sourceSets|variantFilter|beforeVariants|onVariants)\b",script):
            fail("模块包含外部构建脚本或自定义源码/变体逻辑："+name)
        scripts[name] = script
        types[name] = module_kind(script, catalog)
        dependencies[name] = project_deps(script, names)
        doc_paths[name] = [directory + "/" + p for p in PUBLIC_DOCS if directory + "/" + p in files]
        docs[name] = "\n".join(read(p, 128_000) for p in doc_paths[name])
        src = directory + "/src/main/"
        symbols = {PurePosixPath(p).stem.casefold() for p in files
                   if p.startswith(src) and PurePosixPath(p).suffix in CODE | {".xml"}}
        # Search additional declarations only if the request references ASCII identifiers.
        if query_tokens and symbols:
            token_expr = "(" + "|".join(sorted(query_tokens)) + ")([^[:alnum:]_]|$)"
            expr = "(class|interface|object|fun|enum)[[:space:]]+" + token_expr + r"|@\+?id/" + token_expr
            hits = git(repo, "grep", "-I", "-i", "-h", "-o", "-E", "-e", expr, base, "--", src, allowed=(0, 1))
            matched = {t.casefold() for t in re.findall(r"[A-Za-z_][A-Za-z0-9_]+", hits.decode(errors="replace"))}
            symbols.update(matched & query_tokens)
        symbol_index[name] = symbols
    if not types:
        fail("未发现具备可识别构建描述的模块。")
    direct, reasons = choose_modules(requirement, acceptance, {k: dirs[k] for k in types}, symbol_index, docs,
                                     bound_paths=bound_paths)
    if "android" not in types.values():
        fail("项目需要至少一个已识别的 Android 应用或库模块。")
    reverse = defaultdict(set)
    for module, peers in dependencies.items():
        for peer in peers:
            reverse[peer].add(module)
    check = closure(direct, reverse)
    needed = closure(check, dependencies)
    production, review_roots, tests, tasks = set(), set(), set(), []
    build = {settings, *descriptors.values()}
    if root_build:
        build.add(root_build)
    build.update(p for p in files if p in {"gradle.properties","gradle/libs.versions.toml","gradlew","gradle/wrapper/gradle-wrapper.jar","gradle/wrapper/gradle-wrapper.properties"})
    public=set(p for p in PUBLIC_DOCS+("QUALITY.md",) if p in files)
    for name in sorted(needed):
        if name not in types:
            fail("依赖含缺少可识别构建脚本的项目："+name)
        directory=dirs[name]
        if re.search(r"\b(productFlavors|flavorDimensions|androidComponents)\b",scripts[name]):
            fail("模块 "+name+" 定义了 flavor 或自定义变体；当前只支持无 flavor 的标准 Debug 单元测试，需明确变体并接入对应任务。")
        for source_set in ("main", "debug"):
            for folder in ("java", "kotlin", "res"):
                root = f"{directory}/src/{source_set}/{folder}"
                if any(p.startswith(root + "/") for p in files):
                    review_roots.add(root)
                    if name in direct:
                        production.add(root)
        if name in direct:
            public.update(doc_paths[name])
            for ss in ("test","testDebug"):
                for sub in ("java","kotlin"):
                    parent=directory+"/src/"+ss+"/"+sub
                    if any(p.startswith(parent+"/") for p in files):
                        tests.add(parent)
            if not any(p.startswith(directory+"/src/") for p in tests):
                tests.add(directory+"/src/test/java")
        if name in check:
            task=name+(":testDebugUnitTest" if types[name]=="android" else ":test")
            tasks.append({"task":task,"module":name,"module_dir":directory,
                          "role":"changed" if name in direct else "dependent"})
        for p in files:
            if any(p.startswith(directory+"/src/"+ss+"/") for ss in ("main","debug","test","testDebug")):
                build.add(p)
            if p.startswith(directory+"/") and "/" not in p[len(directory)+1:] and p.endswith((".pro",".rules")):
                build.add(p)
    build.difference_update(public)
    if not production:
        fail("命中的模块没有可识别的标准生产源码或布局目录。")
    reasons.extend("反向依赖回归："+name for name in sorted(check-set(direct)))
    query = (requirement + "\n" + "\n".join(acceptance)).casefold()
    return {"production_roots":sorted(production),"review_production_roots":sorted(review_roots),
            "test_roots":sorted(tests),"public_files":sorted(public),
            "api_signatures":public_signatures(direct, dirs, doc_paths, files, read, query),
            "build_files":sorted(build),"modules":direct,"dependencies":{k:sorted(v) for k,v in dependencies.items()},
            "tasks":sorted(tasks,key=lambda t:(t["role"]!="changed",t["module"])),"rationale":reasons}


# A small projection for independent tests in modules without API documentation.
# No source line is passed through. Each exported item is rebuilt from selected
# declaration groups, in a top-level type or the top-level Kotlin file.
SOURCE_TOKEN = re.compile(r'''(""".*?"""|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')|/\*.*?\*/|//[^\n]*''', re.S)
IDENT = r"[A-Za-z_][A-Za-z0-9_]*"
JAVA_TYPE = re.compile(rf"^public\s+(?:(?:final|abstract|sealed|strictfp)\s+)*(class|interface|enum)\s+({IDENT})\b")
KT_TYPE = re.compile(rf"^(?:public\s+)?(?:(?:open|data|abstract|sealed|enum|annotation|value)\s+)*(class|object|interface)\s+({IDENT})\b")
JAVA_METHOD = re.compile(
    rf"^public\s+((?:(?:static|final|abstract|synchronized|default)\s+)*[A-Za-z][\w.$<>?, \[\]]*?)\s+"
    rf"({IDENT})\s*\(([\w.$<>?, \[\]]*)\)\s*(?:throws\s+[\w., ]+)?\s*[;{{]")
KT_METHOD = re.compile(
    rf"^(?:public\s+)?(?:(?:open|abstract|final|override|suspend|inline|operator)\s+)*fun\s+({IDENT})\s*"
    r"\(([\w.:<>?, \[\]]*)\)\s*(?::\s*([A-Za-z][\w.<>?, \[\]]*?))?\s*(?:[={]|$)")


def signature_text(path, source):
    if path.endswith(".xml"):
        source = re.sub(r"<!--.*?-->", "", source, flags=re.S)
        identifiers = sorted(set(re.findall(r'''\bandroid:id\s*=\s*["']@\+id/([a-z][a-z0-9_]*)["']''', source)))
        return "\n".join(["R.layout." + PurePosixPath(path).stem, *("R.id." + name for name in identifiers[:25])])
    source = SOURCE_TOKEN.sub(
        lambda match: ("#" if match.group(1) else " ") + "\n" * match[0].count("\n"), source)
    kotlin = path.endswith(".kt")
    type_pattern = KT_TYPE if kotlin else JAVA_TYPE
    method_pattern = KT_METHOD if kotlin else JAVA_METHOD
    signatures = []
    package = ""
    api_type = None
    depth = 0
    prefix = ""
    for row in source.splitlines():
        line = row.strip()
        if not line:
            continue
        if depth == 0 and re.fullmatch(r"package\s+[\w.]+;?", line):
            package = line.rstrip(";")
        # A modifier or annotation may sit on a preceding line. Only strip a
        # known signaling annotation; unknown annotations suppress extraction.
        modifier = r"(?:private|internal|public|protected|abstract|final|open|inline|override|suspend|static|synchronized|external)"
        if re.fullmatch(r"@[\w.()#]*|" + modifier + r"(?:\s+" + modifier + r")*", line):
            prefix += line + " "
            continue
        header = (prefix + line).strip()
        prefix = ""
        jvm_static = header.startswith("@JvmStatic ")
        if jvm_static:
            header = header[len("@JvmStatic "):].lstrip()
        is_type = type_pattern.match(header) if depth == 0 else None
        if is_type:
            signatures.append(" ".join(is_type.groups()))
            api_type = is_type[2] if "{" in header else None
        elif (depth == 1 and api_type) or (kotlin and depth == 0):
            method = method_pattern.match(header)
            if method and not re.search(r"\b(?:private|internal|protected)\b", method[0]):
                if kotlin:
                    name, arguments, return_type = method.groups()
                    signature = ("@JvmStatic " if jvm_static else "") + "fun " + name + "(" + arguments.strip() + ")"
                    if return_type:
                        signature += ": " + return_type.strip()
                else:
                    return_type, name, arguments = method.groups()
                    signature = "public " + return_type.strip() + " " + name + "(" + arguments.strip() + ")"
                signatures.append(signature)
        depth += line.count("{") - line.count("}")
        if depth <= 0:
            api_type = None
        if len(signatures) >= 35:
            break
    if not signatures:
        return ""
    return "\n".join(([package] if package else []) + signatures)


def public_signatures(direct, dirs, doc_paths, files, read, query):
    """Bound the scan and output; prioritize symbols mentioned by the request."""
    candidates = set()
    for name in direct:
        if any(PurePosixPath(path).name in {"PUBLIC-API.md", "API.md", "CONTRACT.md"} for path in doc_paths[name]):
            continue
        base = dirs[name] + "/src/"
        for path, (_, _, _, size) in files.items():
            if not path.startswith(base + "main/") or size > 256_000:
                continue
            tail = path.removeprefix(base + "main/")
            if re.fullmatch(r"(?:java|kotlin)/.+\.(?:java|kt)|res/layout(?:-[\w+-]+)?/[a-z][a-z0-9_]*\.xml", tail):
                candidates.add(path)
    ordered = sorted(candidates, key=lambda p: (PurePosixPath(p).stem.casefold() not in query, p))
    signatures = {}
    total = 0
    for path in ordered[:80]:
        value = signature_text(path, read(path))
        if value:
            total += len(value) + len(path)
            if total > 12_000:
                break
            signatures[path] = value
    return signatures
