"""Recognize committed build/test inputs. Execute only fixed native test adapters."""
import ast
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import platform
import re
import selectors
import signal
import stat
import subprocess
import sys
import tempfile
import time
import tomllib
import xml.etree.ElementTree as ET

PUBLIC = {"PUBLIC-API.md", "CONTRACT.md", "QUALITY.md", "API.md", "AGENTS.md", "CONTRIBUTING.md", "STANDARDS.md"}
JS = {".js", ".cjs", ".mjs"}
RESERVED = {"private", "private-roles", "role-docs", "secrets", "credentials", "secrets.json",
            "credentials.json", "local.properties", "key.properties", "node_modules", "build", "dist",
            "target", "vendor", "__pycache__", "site-packages", "venv", "coverage"}
PY_COMMAND = ["python3", "-m", "unittest", "discover", "-s", "tests", "-v"]
NODE_COMMAND = ["node", "--test", "--test-reporter=junit"]
MAX_FILES = 3000


def _git(repo, *args):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_OPTIONAL_LOCKS="0",
               GIT_NO_REPLACE_OBJECTS="1")
    result = subprocess.run(["git", "-C", str(repo), "-c", "core.hooksPath=" + os.devnull,
                             "-c", "core.fsmonitor=false", *args], capture_output=True, env=env, timeout=30)
    if result.returncode:
        raise ValueError("无法读取指定的 Git 仓库或基线提交。")
    return result.stdout


def _allowed(path):
    p = PurePosixPath(path)
    return (not p.is_absolute() and str(p) == path and len(p.parts) > 0
            and all(re.fullmatch(r"[a-zA-Z0-9_][\w.+-]*", s, re.ASCII) and s.lower() not in RESERVED for s in p.parts)
            and p.suffix.lower() not in {".key", ".pem", ".keystore", ".p12", ".jks", ".env"})


def _test_path(p):
    return p.startswith(("test/", "tests/"))


def _node_entry(path):
    name=PurePosixPath(path).name
    return (_test_path(path) and PurePosixPath(path).suffix in JS and
            (path.startswith("test/") or name.startswith("test-") or re.search(r"\.(?:test|spec)\.",name)))


def _uses_unittest(text):
    try:
        code = ast.parse(text)
    except SyntaxError:
        return False
    return any((isinstance(n, ast.Import) and any(a.name == "unittest" for a in n.names))
               or (isinstance(n, ast.ImportFrom) and n.module == "unittest") for n in ast.walk(code))


def inspect_project(repo, base=None):
    """Inspect an immutable Git tree. No repository program or user-supplied command is run."""
    repo = Path(repo).resolve(strict=True)
    if Path(_git(repo, "rev-parse", "--show-toplevel").decode().strip()).resolve() != repo:
        raise ValueError("请指定 Git 仓库根目录。")
    if base is not None and (not isinstance(base,str) or not re.fullmatch(r"[\w./-]{1,200}",base)):
        raise ValueError("提交引用格式错误。")
    base = _git(repo,"rev-parse","--verify","--end-of-options",(base or "HEAD")+"^{commit}").decode().strip()
    rows = _git(repo,"ls-tree","-rlz",base).split(b"\0")
    files = {}
    for row in filter(None,rows):
        meta, path = row.split(b"\t",1)
        path = os.fsdecode(path)
        if _allowed(path):
            mode, kind, oid, size = meta.decode().split()
            files[path] = (mode, kind, oid, int(size) if size.isdigit() else 0)
    names = set(files)

    def read(p):
        mode, kind, oid, size = files[p]
        if kind != "blob" or mode not in ("100644","100755") or size > 160_000:
            raise ValueError("测试入口或构建信息的文件类型、大小不受支持：" + p)
        return _git(repo,"cat-file","blob",oid).decode("utf-8")

    manifests = []
    def manifest(kind, present):
        selected = sorted(names.intersection(present))
        if selected:
            manifests.append((kind,selected))

    manifest("gradle", {"settings.gradle", "settings.gradle.kts", "build.gradle", "build.gradle.kts"})
    manifest("maven", {"pom.xml"})
    manifest("go", {"go.mod", "go.work"})
    manifest("rust", {"Cargo.toml"})
    manifest("node", {"package.json"})
    manifest("python", {"pyproject.toml", "setup.py", "setup.cfg", "requirements.txt"})
    if not manifests and any(p.startswith("tests/test_") and p.endswith(".py") for p in names):
        manifests.append(("python", []))
    evidence, modules = [], []
    details, extra_snapshot = {}, []
    profile, kind, reason = "unknown", "unknown", "未发现支持识别的根构建入口。"
    prod, tests, proots, troots, commands = [], [], [], [], []
    if len(manifests) > 1:
        kind = profile = "mixed"
        reason = "根目录同时声明多个技术栈，请选择其独立仓库或接入组合构建适配器。"
        evidence = [p for _, markers in manifests for p in markers]
    elif manifests:
        kind, evidence = manifests[0]
        profile = kind
        reason = "已根据提交中的入口识别项目；当前执行器尚未接入该技术栈。"
        if kind == "gradle":
            builds = sorted(p for p in names if PurePosixPath(p).name in {"build.gradle", "build.gradle.kts"})
            catalogs = [p for p in ("gradle/libs.versions.toml",) if p in names]
            if len(builds) > 150:
                raise ValueError("构建模块过多，请提供独立仓库或接入构建模型。")
            if any(re.search(r"com\.android\.(application|library|dynamic-feature)", read(p))
                   for p in builds + catalogs):
                profile = kind = "android"
                reason = "检测到 Android Gradle 插件，请路由到 Android 多模块适配器。"
            evidence = sorted(set(evidence + builds + catalogs))
            modules = sorted({str(PurePosixPath(p).parent) for p in builds})
        elif kind in ("go", "rust", "maven"):
            marker = {"go": "go.mod", "rust": "Cargo.toml", "maven": "pom.xml"}[kind]
            modules = sorted({str(PurePosixPath(p).parent) for p in names if PurePosixPath(p).name == marker})
        elif kind == "python":
            tests = sorted(p for p in names if p.startswith("tests/") and p.endswith(".py"))
            discovery = [p for p in tests if PurePosixPath(p).name.startswith("test_")]
            pkgs = {p.split("/")[0] for p in names if p.count("/") == 1 and p.endswith("/__init__.py")
                    and not _test_path(p)}
            src = [p for p in names if p.startswith("src/") and p.endswith(".py")]
            prod = sorted(p for p in names if p.endswith(".py") and not _test_path(p)
                          and (p in src or p.split("/")[0] in pkgs
                               or ("/" not in p and p not in {"setup.py","conftest.py","noxfile.py"})))
            proots = sorted({("src/" + p.split("/")[1]) if p.startswith("src/") and p.count("/") > 1
                             else str(PurePosixPath(p).parts[0]) if "/" in p else "."
                             for p in prod})
            modules = sorted({r.removeprefix("src/") for r in proots})
            troots = ["tests"]
            reason = "当前支持标准库 unittest、tests/test_*.py 与零外部测试依赖。请核对测试入口或接入项目适配器。"
            config = tomllib.loads(read("pyproject.toml")) if "pyproject.toml" in names else {}
            deps = config.get("project", {}).get("dependencies", [])
            custom = set(config.get("tool", {})) & {"pytest", "poetry"}
            requirements = [p for p in names if "/" not in p and p.startswith("requirements") and p.endswith(".txt")]
            external = bool(deps or custom or any(any(s.strip() and not s.lstrip().startswith("#")
                            for s in read(p).splitlines()) for p in requirements))
            if len(discovery) > 500:
                raise ValueError("测试入口超过 500 个文件，请拆分项目。")
            unittest_file = next((p for p in discovery if _uses_unittest(read(p))), None)
            if prod and unittest_file and not external:
                profile, reason = "python-unittest", ""
                evidence = sorted(set(evidence + [unittest_file]))
                commands = [PY_COMMAND.copy()]
        elif kind == "node":
            package = json.loads(read("package.json"))
            if not isinstance(package,dict):
                raise ValueError("package.json 需要是 JSON 对象。")
            from typescript_vitest import inspect as inspect_typescript
            typed = inspect_typescript(names, read, package)
            if typed is not None:
                kind, profile, reason = (typed.pop(key) for key in ("kind", "profile", "reason"))
                if "commands" in typed:
                    prod, tests = (typed.pop(key) for key in ("production_files", "test_files"))
                    proots, troots = (typed.pop(key) for key in ("production_roots", "test_roots"))
                    commands, extra_snapshot = (typed.pop(key) for key in ("commands", "extra_snapshot"))
                    evidence += [typed["architecture"]["lockfile"], typed["architecture"]["runner"]["config"], *tests]
                    modules = sorted({p.split("/")[1] if p.startswith("src/") and p.count("/") > 1
                                      else p.split("/")[0] for p in prod})
                    details = typed
            else:
                tests = sorted(p for p in names if _test_path(p) and PurePosixPath(p).suffix in JS)
                prod = sorted(p for p in names if PurePosixPath(p).suffix in JS and not _test_path(p)
                              and (p.startswith(("src/", "lib/")) or "/" not in p))
                proots = sorted({p.split("/")[0] if "/" in p else "." for p in prod})
                troots = sorted({p.split("/")[0] for p in tests})
                modules = [str(package.get("name") or ".")]
                script = package.get("scripts",{}).get("test","")
                external = any(package.get(k) for k in ("dependencies","devDependencies","optionalDependencies",
                                                         "peerDependencies","workspaces"))
                reason = "当前 Node 适配器仅支持零依赖、test/ 或 tests/ 内使用 node:test，测试脚本为 node --test 或省略。"
                if len(tests) > 500:
                    raise ValueError("测试入口超过 500 个文件，请拆分项目。")
                suite = next((p for p in tests if _node_entry(p) and "node:test" in read(p)),None)
                colocated = any(re.search(r"\.(?:test|spec)\.(c?js|mjs)$",p) and not _test_path(p) for p in names)
                if prod and suite and not external and not colocated and script.strip() in {"","node --test"}:
                    profile, reason = "node-test", ""
                    evidence = sorted(set(evidence + [suite]))
                    commands = [NODE_COMMAND.copy()]

    public = sorted(names & PUBLIC)
    # Only role-visible code, public contract and runtime manifest enter a fresh checks checkout.
    snapshot = sorted(set(prod + tests + public + extra_snapshot + [p for p in ("package.json", "pyproject.toml") if p in names]))
    if len(snapshot) > MAX_FILES or sum(files[p][3] for p in snapshot) > 30_000_000:
        raise ValueError("源码与测试快照过大，请缩小工程边界。")
    if any(files[p][0] not in {"100644", "100755"} or files[p][1] != "blob" for p in snapshot):
        raise ValueError("源码、测试或公共契约含符号链接或子模块。")
    if len({p.casefold() for p in snapshot}) != len(snapshot):
        raise ValueError("源码文件存在大小写别名。")
    return dict(kind=kind, profile=profile, supported=bool(commands), reason=reason, evidence=evidence,
                modules=modules, public_files=public, production_files=prod, test_files=tests, production_roots=proots,
                test_roots=troots, snapshot_files=snapshot, commands=commands, base_commit=base, **details)


# The harness is loaded before adding checkout paths. Unittest records each observed method and its source.
PY_HARNESS = r"""
import contextlib, inspect, json, os, sys, unittest
from pathlib import Path
root = Path.cwd()
sys.path[:0] = [str(root / "src"), str(root)]
cases = []
obtain_assertions = sys.argv[1:] == ["--record-assertions"]
assertions = []
class Results(unittest.TestResult):
    def record(self, test, status):
        ident = test.id()
        source = ""
        try:
            loc = Path(inspect.getsourcefile(getattr(test, getattr(test, "_testMethodName", ""), type(test)))).resolve()
            source = str(loc.relative_to(root))
        except (TypeError, ValueError, OSError):
            pass
        name, _, method = ident.rpartition(".")
        cases.append(dict(class_name=name, method_name=method, source=source, status=status))
    def addSuccess(self, t):
        super().addSuccess(t); self.record(t, "passed")
    def addFailure(self, t, err):
        super().addFailure(t, err); self.record(t, "failed")
        if issubclass(err[0], AssertionError):
            assertions.append(t.id())
    def addError(self, t, err):
        super().addError(t, err); self.record(t, "error")
    def addSkip(self, t, why):
        super().addSkip(t, why); self.record(t, "skipped")
    def addExpectedFailure(self, t, err):
        super().addExpectedFailure(t, err); self.record(t, "skipped")
    def addUnexpectedSuccess(self, t):
        super().addUnexpectedSuccess(t); self.record(t, "failed")
    def addSubTest(self, t, sub, err):
        super().addSubTest(t, sub, err)
        if err and issubclass(err[0], AssertionError):
            assertions.append(t.id())
        if err and not any(c["class_name"]+"."+c["method_name"] == t.id() for c in cases):
            self.record(t, "failed" if issubclass(err[0], t.failureException) else "error")
r = Results()
if obtain_assertions:
    sys.argv.pop()
with contextlib.redirect_stdout(sys.stderr):
    unittest.defaultTestLoader.discover("tests", pattern="test*.py").run(r)
for _, problem in r.errors+r.failures:
    print(problem[-12000:], file=sys.stderr)
report = dict(tests_run=r.testsRun,cases=cases)
if obtain_assertions:
    report.update(assertions=assertions, errors=len(r.errors), skips=len(r.skipped),
                  expected_failures=len(r.expectedFailures), unexpected_successes=len(r.unexpectedSuccesses))
print(json.dumps(report,ensure_ascii=True))
raise SystemExit(0 if r.wasSuccessful() else 1)
"""


def _seatbelt(work, scratch, runtime, runtime_dirs, *, executables=(), writable=()):
    def subpaths(dirs):
        return " ".join("(subpath " + json.dumps(str(p)) + ")" for p in dirs)
    exe = json.dumps(str(runtime))
    other = " ".join("(literal " + json.dumps(str(p)) + ")" for p in executables)
    # Explicit host runtime libraries only. No package manager configuration, home or project parent is readable.
    return f"""(version 1)
(deny default)
(import "system.sb")
(deny network*)
(allow sysctl-read)
(allow file-read-metadata)
(allow process-fork)
(allow process-exec (literal {exe}) {other})
(allow signal (target self))
(allow file-read* file-map-executable
    {subpaths([work,scratch,*runtime_dirs])} (literal {exe}) (literal "/dev/null")
    (literal "/dev/random") (literal "/dev/urandom") (literal "/private/etc/localtime")
    (regex #"^/(opt/homebrew|usr/local)/Cellar/[^/]+/[^/]+/lib/[^/]+[.]dylib$"))
(allow file-write* {subpaths([scratch,*writable])} (literal "/dev/null"))
"""


def _run_bounded(argv, work, env, *, stdin=subprocess.DEVNULL):
    proc = subprocess.Popen(argv, cwd=work, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            stdin=stdin, start_new_session=True, close_fds=True)
    chunks = {proc.stdout:bytearray(), proc.stderr:bytearray()}
    deadline = time.monotonic() + 45
    try:
        with selectors.DefaultSelector() as selector:
            for stream in chunks:
                selector.register(stream,selectors.EVENT_READ)
            while selector.get_map():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise ValueError("测试超过 45 秒限制。")
                for event, _ in selector.select(remaining):
                    data = os.read(event.fileobj.fileno(),65_536)
                    if not data:
                        selector.unregister(event.fileobj)
                        continue
                    buf = chunks[event.fileobj]
                    if len(buf) + len(data) > 2_000_000:
                        raise ValueError("测试输出超过 2 MB 限制。")
                    buf.extend(data)
            code = proc.wait(timeout=max(0.1, deadline-time.monotonic()))
        return code, bytes(chunks[proc.stdout]), bytes(chunks[proc.stderr])
    finally:
        try:
            os.killpg(proc.pid,signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.wait()
        for stream in chunks:
            stream.close()


def _node_cases(data, work):
    report = ET.fromstring(data)
    if report.tag != "testsuites":
        raise ValueError("Node 测试进程没有返回 JUnit testsuites。")
    cases = []
    for t in report.iter("testcase"):
        path = t.get("file", "")
        try:
            source = str((work / path).resolve().relative_to(work)) if path else ""
        except ValueError:
            source = ""
        status = ("failed" if t.find("failure") is not None else "error" if t.find("error") is not None
                  else "skipped" if t.find("skipped") is not None else "passed")
        # Node wraps a file-import/syntax failure as a test whose name is the filename.
        if source and t.get("name") in {path,source,str(work/source)} and status=="passed":
            continue  # A helper/empty file can produce a synthetic passing file entry.
        if not source or t.get("name") in {path, source, str(work / source)}:
            status = "error"
        cases.append(dict(class_name=t.get("classname",""), method_name=t.get("name",""),
                          source=source,status=status))
    return cases


def run_checks(repo_snapshot, profile, out_dir, *, record_assertions=False):
    """Run one fresh checkout. The trusted parent captures case evidence outside the sandbox."""
    kind = profile.get("profile") if isinstance(profile,dict) else profile
    out = Path(out_dir).resolve()
    out.mkdir(parents=True,exist_ok=True)
    if any(out.iterdir()):
        raise ValueError("请提供全新的测试产物目录。")
    work = Path(repo_snapshot).resolve(strict=True)
    result = dict(profile=kind, status="error", cases=[], executed=0, failures=0, skipped=0, errors=0,
                  exit_code=None, evidence="checks.json", log="check.log", command=[])
    log = b""
    try:
        if platform.system() != "Darwin" or not Path("/usr/bin/sandbox-exec").is_file():
            raise ValueError("此执行适配器需要 macOS sandbox-exec。")
        if not work.is_dir() or out.is_relative_to(work) or work.is_relative_to(out):
            raise ValueError("源码快照与测试产物须位于独立目录。")
        files = []
        for p in work.rglob("*"):
            relative = p.relative_to(work).as_posix()
            metadata = p.lstat()
            if not _allowed(relative) or p.is_symlink() or not (stat.S_ISREG(metadata.st_mode) or stat.S_ISDIR(metadata.st_mode)):
                raise ValueError("测试快照须只含普通、受托复制的公开构建文件。")
            if p.is_file():
                if metadata.st_nlink != 1:
                    raise ValueError("测试快照不能包含硬链接。")
                files.append(relative)
        if not files or len(files) > MAX_FILES:
            raise ValueError("测试快照为空，或文件数超出上限。")
        if kind == "python-unittest":
            runtime = Path(sys.executable).resolve(strict=True)
            runtime_dirs = [Path(sys.base_prefix).resolve()]
            if runtime_dirs[0] in {Path("/"), Path("/usr"), Path("/usr/local"), Path("/opt/homebrew")}:
                import sysconfig
                runtime_dirs = [Path(sysconfig.get_path("stdlib")).resolve()]
            # Homebrew uses a launcher that execs Python.app behind the scenes.
            real = runtime_dirs[0] / "Resources/Python.app/Contents/MacOS/Python"
            if real.is_file():
                runtime = real.resolve(strict=True)
            args = ["-I", "-S", "-B", "-c", PY_HARNESS]
            if record_assertions:
                args.append("--record-assertions")
            result["command"] = PY_COMMAND.copy()
            result["harness_sha256"] = hashlib.sha256(PY_HARNESS.encode()).hexdigest()
        elif kind == "node-test":
            bins = [Path(p) for p in ("/opt/homebrew/bin/node", "/usr/local/bin/node", "/usr/bin/node",
                                       "/Applications/ChatGPT.app/Contents/Resources/node")]
            runtime = next((b.resolve() for b in bins if b.is_file()),None)
            if runtime is None:
                raise ValueError("找不到已安装的 Node.js 运行时。")
            runtime_dirs = [runtime.parent.parent / "lib"] if runtime.parent.name == "bin" else []
            cases_in_checkout = [p for p in sorted(files) if _node_entry(p)]
            if not cases_in_checkout:
                raise ValueError("找不到标准 Node 单测入口。")
            args = ["--test", "--test-reporter=junit", *cases_in_checkout]
            result["command"] = [*NODE_COMMAND,*cases_in_checkout]
        else:
            raise ValueError("该项目类型没有已接入的测试执行器。")
        with tempfile.TemporaryDirectory(prefix="polyflow-check-") as tmp:
            scratch = Path(tmp).resolve()
            (scratch / "home").mkdir()
            (scratch / "tmp").mkdir()
            policy = scratch / "runner.sb"
            policy.write_text(_seatbelt(work, scratch, runtime, runtime_dirs))
            env = dict(HOME=str(scratch / "home"), TMPDIR=str(scratch / "tmp"), LANG="en_US.UTF-8",
                       PATH="/usr/bin:/bin", OPENSSL_CONF="/dev/null")
            cmd = ["/usr/bin/sandbox-exec", "-f", str(policy), str(runtime), *args]
            code, raw, log = _run_bounded(cmd, work, env)
        result.update(exit_code=code, isolation="macOS sandbox-exec",runtime=str(runtime))
        if code == 71 or (not raw.strip() and log):
            raise ValueError("隔离运行器未产出测试报告，请查看 check.log。")
        name = "unittest.json" if kind == "python-unittest" else "node-junit.xml"
        (out / name).write_bytes(raw)
        result.update(case_artifact=name, case_artifact_sha256=hashlib.sha256(raw).hexdigest())
        cases = json.loads(raw)["cases"] if kind == "python-unittest" else _node_cases(raw,work)
        if not isinstance(cases,list) or len(cases) > 10_000:
            raise ValueError("测试记录数量无效。")
        for case in cases:
            if not isinstance(case,dict) or set(case) != {"class_name","method_name","source","status"} or not all(
                    isinstance(v,str) for v in case.values()) or case["status"] not in {"passed","failed","error","skipped"}:
                raise ValueError("测试方法证据字段无效。")
            if not _test_path(case["source"]) or case["source"] not in files:
                case["status"] = "error"
        skipped = sum(c["status"] == "skipped" for c in cases)
        errors = sum(c["status"] == "error" for c in cases)
        failed = sum(c["status"] == "failed" for c in cases)
        executed = len(cases)-skipped
        status = "error"
        if not errors and code == 0 and executed and not failed:
            status = "passed"
        elif not errors and code != 0 and failed:
            status = "tests_failed"
        result.update(status=status,cases=cases,skipped=skipped,failures=failed,executed=executed,errors=errors)
        if status == "error":
            result["reason"] = "测试未实际执行、运行报错或产物与退出码不一致。"
    except (OSError,ValueError,KeyError,TypeError,ET.ParseError,subprocess.SubprocessError) as exc:
        result["reason"] = str(exc)
    (out / "check.log").write_bytes(log)
    (out / "checks.json").write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    return result
