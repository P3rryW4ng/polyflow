"""Inspect and run a locked, single-package TypeScript Vitest project."""
import base64
from dataclasses import dataclass
import json
import os
from pathlib import Path, PurePosixPath
import platform
import re
import shlex
import shutil
import subprocess
from urllib.parse import urlsplit

from common import WorkflowError, materialize, save, sha

PROFILE = "typescript-vitest"
LOCK = "package-lock.json"
EXTENSIONS = (".ts", ".mts", ".cts")
TEST_NAMES = tuple(f"*.{kind}{suffix}" for kind in ("test", "spec") for suffix in EXTENSIONS)
TEST_FILE = re.compile(r"\.(?:test|spec)\.(?:[mc]?ts)$")
CONFIG_FILE = re.compile(r"(?:vite|vitest)(?:[.][\w-]+)*\.config\.(?:[mc]?[jt]s)$")
IMPORT = re.compile(r"^\s*import\s+(?!type\s)(?:(?P<bindings>[^;'\"\n]+?)\s+from\s+)?['\"](?P<module>[^'\"]+)['\"]")


def _locked_packages(data):
    if not isinstance(data, dict) or data.get("lockfileVersion") not in (2, 3):
        raise WorkflowError("Vitest 需要 npm v2/v3 package-lock.json。")
    packages = data.get("packages")
    if not isinstance(packages, dict) or "" not in packages or len(packages) > 1500:
        raise WorkflowError("npm 锁文件包清单缺失或超过上限。")
    for path, entry in packages.items():
        if not path:
            continue
        if not path.startswith("node_modules/") or any(p in {".", ".."} for p in path.split("/")):
            raise WorkflowError("仅支持 npm registry 中的锁定包。")
        if not isinstance(entry, dict) or entry.get("link") or entry.get("inBundle"):
            raise WorkflowError("锁文件包含链接或捆绑包。")
        url = urlsplit(entry.get("resolved", ""))
        integrity = entry.get("integrity", "")
        try:
            allowed = (url.scheme == "https" and url.netloc == "registry.npmjs.org" and not url.query
                       and not url.fragment and url.path.endswith(".tgz")
                       and integrity.startswith("sha512-")
                       and len(base64.b64decode(integrity[7:], validate=True)) == 64)
        except (TypeError, ValueError):
            allowed = False
        if not allowed:
            raise WorkflowError("锁文件中存在非 npm 官方 registry 或缺少 SHA-512 的依赖：" + path)
    return packages


def _validate_dependencies(manifest, packages):
    for key in ("dependencies", "devDependencies", "optionalDependencies", "peerDependencies"):
        if manifest.get(key, {}) != packages[""].get(key, {}):
            raise WorkflowError("package.json 依赖与 npm 锁文件的根项目不一致。")
    for row in (manifest, *packages.values()):
        for key in ("dependencies", "devDependencies", "optionalDependencies", "peerDependencies"):
            for name, version in row.get(key, {}).items():
                if (not re.fullmatch(r"(?:@[a-zA-Z0-9_.-]+/)?[a-zA-Z0-9_.-]+", name)
                        or not isinstance(version, str)
                        or not re.fullmatch(r"[\w.*^~<>=| +\-]+", version, re.ASCII)):
                    raise WorkflowError("当前只支持 npm registry 包的版本范围：" + name)


def _imports(production, read, dependencies):
    entries, calls, libraries = [], [], []
    available = set(production)
    for path in production:
        lines = read(path).splitlines()
        for index, line in enumerate(lines, 1):
            entry = IMPORT.match(line)
            if entry is None:
                continue
            module = entry["module"]
            fact = {"file": path, "line": index, "text": line.strip()[:220], "specifier": module}
            if not module.startswith("."):
                package = "/".join(module.split("/")[:2]) if module.startswith("@") else module.split("/")[0]
                if package in dependencies and len(libraries) < 45:
                    libraries.append({**fact, "package": package, "declared_in": "package.json"})
                continue
            target = os.path.normpath(str(PurePosixPath(path).parent / module))
            if target not in available:
                base = target.removesuffix(".js").removesuffix(".mjs").removesuffix(".cjs")
                candidates = [base + ending for ending in EXTENSIONS] + [base + "/index.ts"]
                target = next((name for name in candidates if name in available), None)
            if target is None or len(entries) >= 70:
                continue
            entries.append({**fact, "target": target})
            bindings = entry["bindings"] or ""
            names = re.findall(r"(?:^|[,{])\s*(\w+)(?:\s+as\s+(\w+))?\s*(?=[,}]|$)", bindings)
            if names:
                pattern = re.compile(r"(?<![\w.])(" + "|".join(alias or name for name, alias in names) + r")\s*\(")
                for row, text in enumerate(lines, 1):
                    if row != index and pattern.search(text) and len(calls) < 70:
                        calls.append({"file": path, "line": row, "text": text.strip()[:240], "import_target": target})
    return {"imports": entries, "call_sites": calls, "imported_dependencies": libraries}


def inspect(names, read, package):
    """Return a supported plan, or a precise reason for refusing this project."""
    paths = sorted(p for p in names if PurePosixPath(p).suffix in EXTENSIONS)
    if not paths:
        return None
    declined = {"kind": "typescript", "profile": "typescript"}
    try:
        if package.get("workspaces") or package.get("packageManager", "npm").split("@", 1)[0] != "npm":
            raise WorkflowError("当前只支持单包 npm 项目。")
        if LOCK not in names or names & {"pnpm-lock.yaml", "yarn.lock", "bun.lock", "bun.lockb", "npm-shrinkwrap.json"}:
            raise WorkflowError("需要唯一的 npm package-lock.json，不能混用包管理器。")
        deps = {**package.get("dependencies", {}), **package.get("devDependencies", {})}
        packages = _locked_packages(json.loads(read(LOCK)))
        _validate_dependencies(package, packages)
        if any(k not in deps or "node_modules/" + k not in packages for k in ("vitest", "typescript")):
            raise WorkflowError("package.json 和锁文件须声明 Vitest 和 TypeScript。")
        scripts = []
        for name, script in package.get("scripts", {}).items():
            if not isinstance(script, str) or not re.fullmatch(r"[a-zA-Z0-9][\w:.-]{0,90}", name, re.ASCII):
                continue
            if re.fullmatch(r"vitest\s+run(?:\s+--config(?:=|\s+)[a-zA-Z0-9][\w./-]*)?", script.strip()):
                scripts.append((name, script))
        if len(scripts) != 1:
            raise WorkflowError("未能确定唯一的单次运行 Vitest npm 脚本。")
        name, script = scripts[0]
        parts = shlex.split(script.replace("--config=", "--config "))
        if len(parts) > 2:
            config = parts[3]
            if str(PurePosixPath(config)) != config or ".." in PurePosixPath(config).parts or config not in names:
                raise WorkflowError("Vitest 脚本引用的配置必须位于快照内。")
        else:
            configs = sorted(p for p in names if "/" not in p and CONFIG_FILE.fullmatch(p))
            if len(configs) != 1:
                raise WorkflowError("未能确定唯一的 Vitest 配置，请检查测试脚本。")
            config = configs[0]
        tests = [p for p in paths if TEST_FILE.search(p)]
        test_roots = sorted({str(PurePosixPath(p).parent) for p in tests})
        source = [p for p in paths if p not in tests and p != config and not p.endswith(".d.ts")
                  and not CONFIG_FILE.fullmatch(PurePosixPath(p).name)]
        if not source or not tests:
            raise WorkflowError("没有发现 TypeScript 源码或现有 *.test/ *.spec 单测入口。")
        configs = sorted({config, *(p for p in names if re.fullmatch(r"tsconfig(?:\.[\w-]+)?\.json", p))})
        command = ["npm", "--ignore-scripts", "run", name, "--", "--reporter=json"]
        return {**declined, "profile": PROFILE, "reason": "", "production_files": source, "test_files": tests,
                "production_roots": sorted({str(PurePosixPath(p).parent) for p in source}),
                "test_roots": test_roots, "extra_snapshot": [LOCK, *configs, *paths],
                "extensions": list(EXTENSIONS), "test_naming": list(TEST_NAMES), "commands": [command],
                "architecture": {"language": "TypeScript", "package_manager": "npm", "lockfile": LOCK,
                    "runner": {"manifest": "package.json", "script": name, "value": script, "config": config,
                               "vitest_version": packages["node_modules/vitest"]["version"]},
                    **_imports(source, read, package.get("dependencies", {}))}}
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        return {**declined, "reason": str(exc)}


def _env(scratch, runtime):
    return {"HOME": str(scratch), "TMPDIR": str(scratch), "PATH": str(runtime.parent) + ":/usr/bin:/bin",
            "LANG": "en_US.UTF-8", "CI": "true", "npm_config_cache": str(scratch / "npm-cache"),
            "npm_config_userconfig": str(scratch / "npm-user.ini"),
            "npm_config_globalconfig": str(scratch / "npm-global.ini"),
            "npm_config_registry": "https://registry.npmjs.org/", "npm_config_update_notifier": "false"}


def prepare(folder, original, plan):
    from project import _run_bounded
    if platform.system() != "Darwin" or not Path("/usr/bin/sandbox-exec").is_file():
        raise WorkflowError("TypeScript Vitest 执行器需要 macOS sandbox-exec。")
    node, npm = shutil.which("node"), shutil.which("npm")
    if not node or not npm:
        raise WorkflowError("找不到 Node.js 或 npm，无法运行锁定的 Vitest 依赖。")
    runtime, cli = Path(node).resolve(), Path(npm).resolve()
    install = ["ci", "--ignore-scripts", "--no-audit", "--no-fund"]
    materialize(folder, {name: original[name] for name in ("package.json", LOCK)})
    _validate_dependencies(json.loads(original["package.json"][0]), _locked_packages(json.loads(original[LOCK][0])))
    code, stdout, stderr = _run_bounded([str(runtime), str(cli), *install], folder, _env(folder, runtime))
    if code:
        detail = (stderr or stdout)[-2400:].decode(errors="replace")
        raise WorkflowError("npm ci 未能安装锁定依赖：" + detail)
    if sha((folder / LOCK).read_bytes()) != sha(original[LOCK][0]):
        raise WorkflowError("npm ci 修改了锁文件。")
    return Vitest(runtime, cli, folder / "node_modules", plan, ["npm", *install], sha(original[LOCK][0]))


def _cases(raw, work, plan):
    report = json.loads(raw)
    if not isinstance(report.get("testResults"), list):
        raise WorkflowError("Vitest 未返回有效用例报告。")
    cases, broken = [], False
    for suite in report["testResults"]:
        source = (work / suite["name"]).resolve().relative_to(work).as_posix()
        parent = str(PurePosixPath(source).parent)
        if (not TEST_FILE.search(source) or parent not in plan["test_roots"] or not (work / source).is_file()):
            raise WorkflowError("Vitest 用例来源超出已登记的测试范围：" + source)
        assertions = suite["assertionResults"]
        broken |= suite.get("status") == "failed" and not any(item["status"] == "failed" for item in assertions)
        for item in assertions:
            status = {"passed": "passed", "pending": "skipped", "skipped": "skipped", "todo": "skipped"}.get(item["status"])
            if item["status"] == "failed" and any("AssertionError:" in failure for failure in item.get("failureMessages", [])):
                status = "failed"
            cases.append({"source": source, "class_name": " > ".join(item["ancestorTitles"]),
                          "method_name": item["title"], "status": status or "error"})
    keys = [(c["source"], c["method_name"]) for c in cases]
    if len(cases) > 10_000 or len(keys) != len(set(keys)):
        raise WorkflowError("Vitest 报告存在过多或标题重复的用例。")
    return cases, broken


@dataclass(frozen=True)
class Vitest:
    node: Path
    npm: Path
    dependencies: Path
    plan: dict
    install_command: list
    lock_sha256: str

    def run(self, work, out):
        from project import _run_bounded, _seatbelt
        work = work.resolve(strict=True)
        out.mkdir()
        scratch = work.parent / (work.name + "-runner")
        scratch.mkdir()
        command = [*self.plan["commands"][0], "--outputFile", str(scratch / "vitest.json")]
        result = {"profile": PROFILE, "status": "error", "command": command, "cwd": str(work),
                  "installation": self.install_command, "lock_sha256": self.lock_sha256,
                  "cases": [], "executed": 0, "failures": 0, "skipped": 0, "errors": 0, "exit_code": None,
                  "isolation": "macOS sandbox-exec (offline)", "evidence": "checks.json", "log": "check.log"}
        log = b""
        modules = work / "node_modules"
        modules.symlink_to(self.dependencies, target_is_directory=True)
        try:
            cached = [self.dependencies / name for name in (".vite", ".vite-temp")]
            for directory in cached:
                directory.mkdir(exist_ok=True)
            esbuild = sorted(self.dependencies.glob("@esbuild/darwin-*/bin/esbuild"))
            policy = scratch / "runner.sb"
            policy.write_text(_seatbelt(work, scratch, self.node,
                [self.npm.parent.parent, self.dependencies, self.node.parent.parent / "lib"],
                executables=[Path("/bin/bash"), Path("/usr/bin/env"),
                             (self.dependencies / ".bin/vitest").resolve(), *esbuild], writable=cached))
            code, stdout, stderr = _run_bounded(["/usr/bin/sandbox-exec", "-f", str(policy), str(self.node),
                                               str(self.npm), *command[1:]], work,
                                               {**_env(scratch, self.node), "OPENSSL_CONF": os.devnull,
                                                "npm_config_script_shell": "/bin/bash"})
            log = stdout + stderr
            result["exit_code"] = code
            artifact = scratch / "vitest.json"
            if not artifact.is_file() or artifact.is_symlink() or artifact.stat().st_size > 2_000_000:
                raise WorkflowError("Vitest 未生成用例报告，请查看 check.log。")
            raw = artifact.read_bytes()
            (out / "vitest.json").write_bytes(raw)
            result.update(case_artifact="vitest.json", case_artifact_sha256=sha(raw))
            cases, broken = _cases(raw, work, self.plan)
            failures = sum(row["status"] == "failed" for row in cases)
            skipped = sum(row["status"] == "skipped" for row in cases)
            errors = sum(row["status"] == "error" for row in cases) + int(broken)
            executed = len(cases) - skipped
            if executed and not errors and code == 0 and not failures:
                result["status"] = "passed"
            elif executed and not errors and code == 1 and failures:
                result["status"] = "tests_failed"
            else:
                result["reason"] = "Vitest 没有执行用例、加载失败或退出状态与报告不一致。"
            result.update(cases=cases, executed=executed, failures=failures, skipped=skipped, errors=errors)
        except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
            result["reason"] = str(exc)
        finally:
            modules.unlink()
        (out / "check.log").write_bytes(log)
        save(out / "checks.json", result)
        return result
