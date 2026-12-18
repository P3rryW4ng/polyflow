"""Opt-in copy gate: use the locked compiler directly on a fresh, read-only source tree."""
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

from archive_job import _data
from common import WorkflowError, canonical, materialize, save, sha, snapshot_digest
from typescript_trace import require
from typescript_vitest import CONFIG_FILE, EXTENSIONS, LOCK, TEST_FILE, _env

CONFIG = "tsconfig.copy.json"
SCRIPT = "check:copy-types"
COMMAND = ("tsc", "--noEmit", "--project", CONFIG)
OPTIONS = dict(strict=True, noEmit=True, module="ESNext", moduleResolution="Bundler", target="ES2022", types=[])
LOG, RECEIPT = "typecheck.log", "typecheck.json"


def enabled(files):
    """A named, unsupported check must not silently fall back to Vitest-only acceptance."""
    try:
        scripts = json.loads(files["package.json"][0]).get("scripts", {})
        if SCRIPT not in scripts:
            return False
        require(scripts[SCRIPT] == " ".join(COMMAND), "副本类型检查脚本不在支持范围。")
        _inputs(files)
        return True
    except (KeyError, AttributeError, ValueError, TypeError) as exc:
        if isinstance(exc, WorkflowError):
            raise
        raise WorkflowError("无法验证副本类型检查配置。") from exc


def _inputs(files):
    sources = sorted(name for name in files if name.endswith(EXTENSIONS)
                     and not (TEST_FILE.search(name) or CONFIG_FILE.fullmatch(Path(name).name)
                              or name.endswith(".d.ts")))
    roots = sorted({name.split("/")[0] for name in sources})
    config = json.loads(files[CONFIG][0])
    require(sources and all("/" in p for p in sources)
            and canonical(config) == canonical(dict(compilerOptions=OPTIONS, include=roots)),
            "副本类型检查须使用限定的严格配置并覆盖全部生产根目录。")
    return sources


def _result(files, raw, code, cwd):
    """Reparse the compiler output. Never classify setup failures as code diagnostics."""
    sources = _inputs(files)
    included, diagnostics = set(), []
    require(Path(cwd).is_absolute(), "类型检查没有独立的工作路径。")
    for line in raw.decode("utf-8").splitlines():
        if line.startswith(cwd + "/"):
            included.add(line[len(cwd)+1:])
        elif re.fullmatch(r"/.+/typescript/lib/lib[.\w-]*\.d\.ts", line):
            continue
        else:
            match = re.fullmatch(r"(.+)\(([1-9]\d*),([1-9]\d*)\): error (TS\d+): (.+)", line)
            require(match and match[1] in sources, "类型检查包含非生产源码诊断或无法识别的编译器输出。")
            diagnostics.append(dict(file=match[1], line=int(match[2]), column=int(match[3]),
                                    code=match[4], message=match[5]))
    require(sorted(included) == sources and type(code) is int
            and ((diagnostics and code in (1, 2)) or (not diagnostics and code == 0)),
            "类型检查覆盖范围、退出码或诊断不匹配。")
    package = json.loads(files[LOCK][0])["packages"]["node_modules/typescript"]
    return dict(status="failed" if diagnostics else "passed", diagnostics=diagnostics, cwd=cwd,
                exit_code=code, command=[*COMMAND, "--pretty", "false", "--listFiles"],
                log=LOG, log_sha256=sha(raw), snapshot_sha256=snapshot_digest(files),
                version=package["version"], lock_sha256=sha(files[LOCK][0]), sources=sources)


def run(runner, files, out):
    """Use a separate compiler process and scratch directory, without running package scripts."""
    from project import _run_bounded, _seatbelt
    try:
        out = Path(out).absolute()
        require(enabled(files) and out.is_dir() and out.resolve() == out
                and not any(os.path.lexists(out/name) for name in (LOG, RECEIPT)),
                "类型检查须显式启用并使用新证据目录。")
        package = runner.dependencies/"typescript"
        tsc = package/"bin/tsc"
        locked = json.loads(files[LOCK][0])["packages"]["node_modules/typescript"]
        installed = json.loads(_data(package/"package.json"))
        require(runner.lock_sha256 == sha(files[LOCK][0]) and installed["name"] == "typescript"
                and installed["version"] == locked["version"] and tsc.resolve() == tsc and tsc.is_file(),
                "TypeScript 编译器与锁文件不符。")
        with tempfile.TemporaryDirectory(prefix="polyflow-tsc-") as tmp:
            root = Path(tmp).resolve()
            work, scratch = root/"project", root/"scratch"
            materialize(work, files)
            scratch.mkdir()
            policy = scratch/"compiler.sb"
            policy.write_text(_seatbelt(work, scratch, runner.node, [package, runner.node.parent.parent/"lib"]))
            argv = ["/usr/bin/sandbox-exec", "-f", str(policy), str(runner.node), str(tsc),
                    *COMMAND[1:], "--pretty", "false", "--listFiles"]
            env = {**_env(scratch, runner.node), "OPENSSL_CONF": os.devnull}
            code, stdout, stderr = _run_bounded(argv, work, env)
            raw = stdout + stderr
            with (out/LOG).open("xb") as stream:
                stream.write(raw)
            require(not stderr and all(_data(work/p) == body and os.access(work/p, os.X_OK) == mode
                                       for p,(body,mode) in files.items()), "编译器运行异常或类型检查期间项目发生变化。")
            summary = _result(files, raw, code, str(work))
            save(out/RECEIPT, summary)
            return summary
    except WorkflowError:
        raise
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError) as exc:
        raise WorkflowError("无法执行锁定的副本类型检查。") from exc


def verify(files, out, summary):
    """Verify both passing and failing evidence. The caller decides whether a pass is required."""
    try:
        out = Path(out).absolute()
        require(enabled(files), "项目未声明副本类型检查。")
        raw = _data(out/LOG)
        check = json.loads(_data(out/RECEIPT))
        expected = _result(files, raw, check["exit_code"], check["cwd"])
        require(canonical(check) == canonical(summary) == canonical(expected), "类型检查证据与快照、日志或诊断不符。")
        return True
    except WorkflowError:
        raise
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise WorkflowError("无法核实副本类型检查证据。") from exc
