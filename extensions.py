"""Owner-registered Python adapters. A job can select among registered adapters, never install one."""
import hashlib
import inspect
import os
from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath
import re
import stat
import types

from common import safe_path, save
from project import _allowed, _git


def _read_adapter(name,config):
    if not isinstance(name,str) or not Path(name).is_absolute() or Path(name).suffix!=".py":
        raise ValueError("扩展必须是明确指定的绝对 .py 文件路径。")
    p=Path(name)
    resolved=p.resolve(strict=True)
    protected=[Path(config[key]).resolve(strict=True) for key in ("workspace","input_root")]
    private=Path(config.get("private_root",Path(__file__).resolve().parent/"private-roles")).resolve()
    if (p.is_symlink() or any(p.is_relative_to(root) or resolved.is_relative_to(root) for root in [*protected,private])
            or any(part in {".git",".codex",".claude",".ssh",".aws","private-roles","role-docs"}
                   for part in resolved.parts)):
        raise ValueError("扩展应是独立可信目录中的普通文件，请勿放在项目、资料或角色目录内。")
    fd=os.open(resolved,os.O_RDONLY|os.O_NOFOLLOW)
    with os.fdopen(fd,"rb") as stream:
        info=os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink!=1 or not 0<info.st_size<=150_000:
            raise ValueError("扩展文件类型或大小无效。")
        data=stream.read(150_001)
        if len(data)!=info.st_size:
            raise ValueError("扩展内容在读取时变化。")
    return resolved,data


def register(paths,config):
    if not isinstance(paths,list) or len(paths)>8:
        raise ValueError("每个项目最多登记八个受信项目适配器。")
    result=[]
    for path in paths:
        real,data=_read_adapter(str(path),config)
        result.append({"path":str(real),"sha256":hashlib.sha256(data).hexdigest()})
    if len({r["path"] for r in result})!=len(result):
        raise ValueError("同一扩展重复登记。")
    return result


def _load(row,config):
    if (not isinstance(row,dict) or set(row)!={"path","sha256"} or
            not isinstance(row["sha256"],str) or not re.fullmatch("[a-f0-9]{64}",row["sha256"])):
        raise ValueError("扩展登记缺少路径或 SHA256。")
    real,data=_read_adapter(row["path"],config)
    if str(real)!=row["path"] or hashlib.sha256(data).hexdigest()!=row["sha256"]:
        raise ValueError("已登记的扩展身份或内容发生变化，请核对后重新登记。")
    # Execute exactly the bytes that were checked; never import a stale cached .pyc.
    module=types.ModuleType("polyflow_adapter_"+row["sha256"])
    module.__file__=str(real)
    exec(compile(data,str(real),"exec"),module.__dict__)
    for name,args in (("inspect",3),("run_checks",3)):
        callback=getattr(module,name,None)
        if not callable(callback):
            raise ValueError("扩展缺少 "+name+" 接口。")
        inspect.signature(callback).bind(*([None]*args))
    return module


def _plan(repo,base,raw):
    if not isinstance(raw,dict) or raw.get("base_commit")!=base or raw.get("supported") is not True:
        raise ValueError("扩展须显式返回绑定当前提交且支持执行的计划，或返回 None。")
    for key in ("kind","profile","reason"):
        if not isinstance(raw.get(key),str) or (key!="reason" and not raw[key]):
            raise ValueError("扩展计划缺少 "+key+"。")
    lists=("production_files","test_files","production_roots","test_roots","snapshot_files","public_files",
           "evidence","modules","extensions","test_naming")
    for key in lists:
        values=raw.get(key)
        if not isinstance(values,list) or not all(isinstance(v,str) and v for v in values) or len(values)>3000:
            raise ValueError("扩展计划字段无效："+key)
        if key not in {"public_files","test_files"} and not values:
            raise ValueError("扩展计划字段为空："+key)
    exts=raw["extensions"]
    if any(not re.fullmatch(r"\.[a-zA-Z0-9]{1,12}",ext) for ext in exts) or any(
            not re.fullmatch(r"[A-Za-z0-9_.*-]{1,70}",g) or "*" not in g for g in raw["test_naming"]):
        raise ValueError("扩展文件后缀或测试文件名匹配规则无效。")
    if not isinstance(raw.get("commands"),list) or not raw["commands"] or any(
        not isinstance(argv,list) or not argv or not all(isinstance(a,str) and a for a in argv) for argv in raw["commands"]):
        raise ValueError("扩展须给出用于展示的固定 argv 命令。")
    listed=set(raw["snapshot_files"])
    if set(raw["production_files"])&set(raw["test_files"]) or not set(
            raw["production_files"]+raw["test_files"]+raw["public_files"])<=listed:
        raise ValueError("扩展的源码、测试与执行快照不一致。")
    if any(PurePosixPath(p).suffix.lower() not in {".txt",".md"} for p in raw["public_files"]):
        raise ValueError("跨角色公开上下文须为明确的文本文档。")
    for p in listed | set(raw["evidence"]):
        safe_path(p)
        if not _allowed(p):
            raise ValueError("扩展计划选了私有目录或不支持的文件名。")
    for root in raw["production_roots"]+raw["test_roots"]:
        if root!="." and not _allowed(root):
            raise ValueError("扩展源码根目录无效。")
    for key,roots in (("production_files","production_roots"),("test_files","test_roots")):
        for name in raw[key]:
            if PurePosixPath(name).suffix not in exts or not any(
                    name.startswith(root+"/") or (root=="." and "/" not in name) for root in raw[roots]):
                raise ValueError("扩展文件与角色根目录或扩展名不符。")
            test_name=any(fnmatchcase(PurePosixPath(name).name,g) for g in raw["test_naming"])
            if test_name!=(key=="test_files"):
                raise ValueError("测试文件匹配规则与已有文件的角色归属不一致。")
    approved={}
    for row in _git(repo,"ls-tree","-rlz",base).split(b"\0"):
        if row:
            meta,name=row.split(b"\t",1)
            mode,kind,oid,size=meta.split()
            if mode in {b"100644",b"100755"} and kind==b"blob":
                approved[os.fsdecode(name)]=int(size)
    if not (listed|set(raw["evidence"]))<=approved.keys() or sum(approved[p] for p in listed)>30_000_000:
        raise ValueError("扩展引用了未提交、特殊类型或超出容量的文件。")
    return dict(raw)


class Extension:
    """Revalidate the pinned program immediately before each role-independent check run."""
    def __init__(self, row, config):
        self.row=dict(row)
        self.config=dict(config)

    def run_checks(self,snapshot,plan,out):
        if plan.get("adapter_sha256")!=self.row["sha256"]:
            raise ValueError("候选计划与注册的适配器版本不一致。")
        snapshot=Path(snapshot).resolve(strict=True)
        out=Path(out).resolve()
        result=_load(self.row,self.config).run_checks(snapshot,plan,out)
        if (not isinstance(result,dict) or result.get("status") not in {"passed","tests_failed","error"} or
                not isinstance(result.get("cases"),list) or not all(isinstance(c,dict) and isinstance(c.get("source"),str)
                and isinstance(c.get("method_name"),str) and c.get("status") in {"passed","failed","skipped","error"}
                for c in result["cases"])):
            raise ValueError("扩展未返回标准测试执行证据。")
        cases=result["cases"]
        if result["status"]=="passed" and (not any(c["status"]=="passed" for c in cases) or
                                             any(c["status"] in {"failed","error"} for c in cases)):
            raise ValueError("扩展宣称通过，但未提供相符的真实执行用例。")
        if result["status"] in {"passed","tests_failed"}:
            for case in cases:
                source=safe_path(case["source"])
                actual=snapshot/source
                if (not case["method_name"].strip() or not actual.is_file() or actual.resolve()!=actual
                        or not any(fnmatchcase(actual.name,g) for g in plan["test_naming"])
                        or not any(source.startswith(r+"/") or (r=="." and "/" not in source) for r in plan["test_roots"])):
                    raise ValueError("扩展返回的用例无法对应到快照中的测试者文件。")
            name=result.get("case_artifact")
            if not isinstance(name,str) or PurePosixPath(name).name!=name:
                raise ValueError("扩展需要保存原始测试框架产物。")
            artifact=out/safe_path(name)
            if (artifact.resolve()!=artifact or not artifact.is_file() or artifact.stat().st_size>8_000_000
                    or hashlib.sha256(artifact.read_bytes()).hexdigest()!=result.get("case_artifact_sha256")):
                raise ValueError("扩展原始测试产物与声明版本不符。")
            failures=sum(c["status"]=="failed" for c in cases)
            skipped=sum(c["status"]=="skipped" for c in cases)
            if (type(result.get("exit_code")) is not int or (result["exit_code"]==0)!=(result["status"]=="passed")
                    or (failures>0)!=(result["status"]=="tests_failed") or result.get("failures")!=failures
                    or result.get("skipped")!=skipped or result.get("executed")!=len(cases)-skipped):
                raise ValueError("扩展的退出码、计数与用例记录不一致。")
        result={**result,"adapter_sha256":self.row["sha256"]}
        save(out/"checks.json",result)
        return result


def route(repo,base,detected,config):
    if detected.get("base_commit")!=base:
        raise ValueError("项目发现计划与本次 Git 提交不一致。")
    rows=config.get("adapters",[])
    if not isinstance(rows,list) or len(rows)>8:
        raise ValueError("扩展登记列表无效。")
    matches=[]
    for row in rows:
        module=_load(row,config)
        raw=module.inspect(Path(repo),base,dict(detected))
        if raw is not None:
            plan=_plan(repo,base,raw)
            plan["adapter_sha256"]=row["sha256"]
            matches.append((plan,Extension(row,config)))
    if len(matches)>1:
        raise ValueError("多个注册扩展声明支持此项目，请只登记一个匹配的适配器。")
    return matches[0] if matches else (detected,None)
