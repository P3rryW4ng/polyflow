"""Owner-registered example: one dependency-free Go module, macOS, standard go test JSON."""
from pathlib import Path, PurePosixPath
import hashlib
import json
import os
import platform
import re
import tempfile

from project import _allowed, _git, _run_bounded

COMMAND=["go","test","-json","-count=1","-mod=readonly","-p=2","-timeout=25s","./..."]
TEST_RE=re.compile(r"(?m)^\s*func\s+(Test[A-Za-z0-9_]*)\s*\(")


def inspect(repo,base,detected):
    if detected["profile"]!="go":
        return None
    names=[os.fsdecode(p) for p in _git(repo,"ls-tree","-r","--name-only","-z",base).split(b"\0") if p]
    if "go.work" in names or [n for n in names if PurePosixPath(n).name=="go.mod"]!=["go.mod"]:
        return None
    mod=_git(repo,"show",base+":go.mod").decode()
    if re.search(r"(?m)^\s*(require|replace|toolchain|tool|exclude|godebug)\b",mod):
        return None
    m=re.search(r"(?m)^module\s+([A-Za-z0-9_./~-]+)\s*$",mod)
    if not m:
        return None
    if any(PurePosixPath(n).suffix in {".s",".c",".cc",".h",".cgo",".swig",".syso"} for n in names):
        return None
    prod,tests=[],[]
    for n in names:
        if not n.endswith(".go"):
            continue
        if not _allowed(n) or len(prod)+len(tests)>=300:
            return None
        raw=_git(repo,"show",base+":"+n)
        if len(raw)>180_000 or re.search(rb"(?m)^//(?:go:(?:embed|build|linkname)|\s*\+build)\b",raw):
            return None
        (tests if n.endswith("_test.go") else prod).append(n)
    if not prod or not tests:
        return None
    proots=sorted({str(PurePosixPath(n).parent) for n in prod})
    return {**detected,"profile":"go-standard","kind":"go","supported":True,"reason":"",
            "modules":[m[1]],"evidence":["go.mod",tests[0]],"production_files":prod,"test_files":tests,
            "production_roots":proots,"test_roots":sorted(set(proots)|{str(PurePosixPath(n).parent) for n in tests}),
            "snapshot_files":sorted(set(prod+tests+detected["public_files"]+["go.mod"])), "commands":[COMMAND.copy()],
            "extensions":[".go"],"test_naming":["*_test.go"],
            "support_limits":"单个无依赖 Go module、已有普通 Test 方法、标准库、CGO 关闭、macOS。无 go.work、嵌入资源或自定义构建标签。"}


def _policy(work,tools,scratch):
    read=" ".join("(subpath "+json.dumps(str(p))+")" for p in (work,tools,scratch))
    binaries=" ".join("(subpath "+json.dumps(str(p))+")" for p in (tools,scratch))
    return f"""(version 1)
(deny default)
(import "system.sb")
(deny network*)
(allow file-read-metadata sysctl-read process-fork)
(allow signal (target self))
(allow process-exec {binaries})
(allow file-read* file-map-executable {read} (literal "/dev/null") (literal "/dev/urandom")
        (literal "/private/etc/localtime"))
(allow file-write* (subpath {json.dumps(str(scratch))}) (literal "/dev/null"))
"""


def _cases(data,work,module):
    definitions={}
    for p in sorted(work.rglob("*_test.go")):
        parent=p.parent.relative_to(work).as_posix()
        package=module if parent=="." else module+"/"+parent
        for name in TEST_RE.findall(p.read_text(encoding="utf-8")):
            if (package,name) in definitions:
                raise ValueError("同一包的测试方法重复，无法归属测试文件。")
            definitions[(package,name)]=p.relative_to(work).as_posix()
    started=set(); observed=[]; broken=False; package_errors=set()
    for line in data.splitlines():
        event=json.loads(line)
        name=event.get("Test")
        package=event.get("Package")
        action=event.get("Action")
        if action=="build-fail":
            broken=True
        if action=="fail" and not name:
            package_errors.add(package)
        if not name or "/" in name:
            continue
        key=(package,name)
        if action=="run":
            started.add(key)
        elif action in {"pass","fail","skip"}:
            if key not in definitions or key not in started:
                broken=True
                continue
            observed.append(dict(source=definitions[key],method_name=name,class_name=package,
                                 status={"pass":"passed","fail":"failed","skip":"skipped"}[action]))
    if package_errors-{c["class_name"] for c in observed if c["status"]=="failed"}:
        broken=True
    return observed,broken


def run_checks(snapshot,plan,out):
    work=Path(snapshot).resolve(strict=True)
    out=Path(out).resolve()
    out.mkdir(parents=True,exist_ok=True)
    if any(out.iterdir()) or out.is_relative_to(work) or work.is_relative_to(out):
        raise ValueError("Go 证据需要独立的新目录。")
    result=dict(profile="go-standard",status="error",exit_code=None,executed=0,failures=0,skipped=0,errors=0,
                command=COMMAND.copy(),cases=[],log="check.log",evidence="checks.json")
    log=b""
    try:
        if platform.system()!="Darwin" or not Path("/usr/bin/sandbox-exec").is_file():
            raise ValueError("示例 Go 适配器需要 macOS sandbox-exec。")
        exe=next((Path(p).resolve() for p in ("/opt/homebrew/bin/go","/usr/local/go/bin/go","/usr/local/bin/go")
                  if Path(p).is_file()),None)
        if exe is None or not (exe.parents[1]/"pkg/tool").is_dir():
            raise ValueError("找不到已安装的标准 Go 工具链。")
        for p in work.rglob("*"):
            if (p.is_symlink() or not _allowed(p.relative_to(work).as_posix()) or
                    not (p.is_dir() or (p.is_file() and p.stat().st_nlink==1))):
                raise ValueError("Go 测试快照包含特殊路径。")
        with tempfile.TemporaryDirectory(prefix="polyflow-go-") as name:
            scratch=Path(name).resolve()
            keys={"HOME":"home","TMPDIR":"tmp","GOPATH":"gopath","GOCACHE":"cache","GOMODCACHE":"mods",
                  "GOTELEMETRYDIR":"telemetry"}
            env={}
            for key,sub in keys.items():
                folder=scratch/sub;folder.mkdir();env[key]=str(folder)
            env.update(GOROOT=str(exe.parents[1]),GOTOOLCHAIN="local",GOENV="off",GOPROXY="off",GOSUMDB="off",
                       GOWORK="off",CGO_ENABLED="0",GOTELEMETRY="off",GOMAXPROCS="2",PATH="/usr/bin:/bin")
            profile=scratch/"go.sb"
            profile.write_text(_policy(work,exe.parents[1],scratch))
            argv=["/usr/bin/sandbox-exec","-f",str(profile),str(exe),*COMMAND[1:]]
            code,raw,log=_run_bounded(argv,work,env)
        result.update(runtime=str(exe),exit_code=code,isolation="macOS sandbox-exec")
        (out/"go-test.jsonl").write_bytes(raw)
        result.update(case_artifact="go-test.jsonl",case_artifact_sha256=hashlib.sha256(raw).hexdigest())
        cases,broken=_cases(raw,work,plan["modules"][0])
        skipped=sum(c["status"]=="skipped" for c in cases)
        failures=sum(c["status"]=="failed" for c in cases)
        ran=len(cases)-skipped
        status="error"
        if not broken and ran:
            if not failures and code==0:
                status="passed"
            elif failures and code!=0:
                status="tests_failed"
        result.update(status=status,cases=cases,executed=ran,failures=failures,skipped=skipped,errors=int(broken))
        if status=="error":
            result["reason"]="没有与源文件匹配的有效 Go 测试结果，或包构建失败，请查看 JSONL 和日志。"
    except (OSError,ValueError,KeyError,TypeError) as exc:
        result["reason"]=str(exc)
    (out/"check.log").write_bytes(log)
    (out/"checks.json").write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n")
    return result
