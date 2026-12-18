"""Storage and Git helpers for project-independent jobs."""
from pathlib import Path, PurePosixPath
from datetime import datetime, timezone
import hashlib
import json
import os
import re
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
ROLES = ("coordinator", "developer", "tester", "reviewer")


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def project_binding(config):
    """Identify the registered project independently of its per-job role settings."""
    return {key: value for key, value in config.items()
            if key not in {"roles", "role_notes", "coordinator_strategy", "writeback_copy", "android_gradle"}}


class WorkflowError(ValueError):
    pass


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def snapshot_digest(files):
    return sha(canonical([[path, sha(body), executable] for path, (body, executable) in sorted(files.items())]))


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def save(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=path.parent, encoding="utf-8", delete=False) as f:
        json.dump(value, f, indent=2, ensure_ascii=False)
        f.write("\n")
    os.replace(f.name, path)


def git(repo, *args, data=None, check=True):
    env = {k:v for k,v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", GIT_OPTIONAL_LOCKS="0",
               GIT_LITERAL_PATHSPECS="1", GIT_NO_REPLACE_OBJECTS="1")
    proc = subprocess.run(["git","-C",str(repo),"-c","core.hooksPath="+os.devnull,"-c","core.fsmonitor=false",*args],
                          env=env,input=data,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=65)
    if check and proc.returncode:
        raise WorkflowError("Git 未能完成 "+args[0]+"，请检查工作区和基线。")
    return proc


def base_of(repo):
    top = git(repo, "rev-parse", "--show-toplevel").stdout.decode().strip()
    if Path(top).resolve() != repo:
        raise WorkflowError("本版交付补丁需要指定 Git 项目根目录。")
    if git(repo, "status", "--porcelain", "--untracked-files=no").stdout:
        raise WorkflowError("已跟踪文件有未提交的修改。请为作业选择干净的工作区，以便对应测试和评审版本。")
    return git(repo, "rev-parse", "--verify", "HEAD^{commit}").stdout.decode().strip()


def safe_path(name):
    if not isinstance(name,str) or not name or "\\" in name or any(ord(c)<32 or c in '"\x7f' for c in name):
        raise WorkflowError("交付路径无效。")
    rel=PurePosixPath(name)
    if rel.is_absolute() or str(rel)!=name or any(p.startswith(".") or p.casefold() in {
            "private-roles","role-docs","secrets","credentials","node_modules","__pycache__","dist","build"} for p in rel.parts):
        raise WorkflowError("交付路径超出项目文件范围。")
    return name


def blobs(repo,base,paths):
    desired=set(paths)
    if len(desired)>3500:
        raise WorkflowError("本次快照超过 3500 个文件，请缩小项目适配范围。")
    entries=[]
    for row in git(repo,"ls-tree","-r","-l","-z",base).stdout.split(b"\0"):
        if not row: continue
        info,raw=row.split(b"\t",1)
        path=raw.decode()
        if path not in desired: continue
        safe_path(path)
        mode,kind,oid,size=info.split()
        if mode not in (b"100644",b"100755") or kind!=b"blob" or int(size)>8_000_000:
            raise WorkflowError("快照中存在不支持的文件类型或大文件。")
        entries.append((path,oid,int(size),mode==b"100755"))
    if len(entries)!=len(desired) or sum(e[2] for e in entries)>64_000_000:
        raise WorkflowError("部分输入未跟踪，或选中的快照过大。")
    if not entries: return {}
    data=git(repo,"cat-file","--batch",data=b"".join(e[1]+b"\n" for e in entries)).stdout
    pos=0; result={}
    for path,oid,size,executable in entries:
        end=data.index(b"\n",pos)
        if data[pos:end]!=oid+b" blob "+str(size).encode(): raise WorkflowError("Git 文件身份不匹配。")
        pos=end+1;result[path]=(data[pos:pos+size],executable);pos+=size+1
    return result


def materialize(root,files):
    root.mkdir(parents=True,exist_ok=True)
    for name,(body,executable) in files.items():
        path=root/safe_path(name)
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_bytes(body);path.chmod(0o755 if executable else 0o644)


def make_patch(tmp,original,changes):
    materialize(tmp, original)
    git(tmp,"init","--template=","-q");git(tmp,"add","-f","--",".")
    materialize(tmp, changes)
    git(tmp,"add","-N","-f","--",*changes)
    return git(tmp,"diff","--no-ext-diff","--no-textconv","--full-index","--binary","--",*changes).stdout


def within(name,root):
    return "/" not in name if root in ("",".") else name.startswith(root.rstrip("/")+"/")


def text_files(files,names):
    result={p:files[p][0].decode("utf-8") for p in names}
    if len(canonical(result))>220000:
        raise WorkflowError("单个角色的上下文超过上限，请缩小本次开发范围。")
    return result


def obj(fields):
    return {"type":"object","properties":fields,"required":list(fields),"additionalProperties":False}


def array(item):
    return {"type":"array","items":item}


STR={"type":"string"}
BOOL={"type":"boolean"}
REFS=array(STR)
FILES=array(obj({"path":STR,"content":STR}))
CONTRACT=obj({"summary":STR,"terms":array(obj({"term":STR,"meaning":STR,"refs":REFS})),
              "acceptance":array(obj({"id":STR,"evidence":array(obj({"ref":STR,"quote":STR})),"verification_hint":STR,
                                      "verification":{"type":"string","enum":["test","policy","review"]}})),
              "bindings":array(obj({"term":STR,"target_id":STR,"reason":STR,"refs":REFS})),"questions":REFS})
DEV=obj({"files":FILES})
TESTER=obj({"files":FILES,"cases":array(obj({"source":STR,"method_name":STR,"acceptance_ids":REFS}))})
MAINTENANCE_COST = obj({
    "status": {"type": "string", "enum": ["已说明", "有遗漏", "不适用"]},
    "explanation": STR,
    "code_evidence": REFS,
    "observed": REFS,
    "inferred": REFS,
})
REVIEW=obj({"approved":BOOL,"reason":STR,"test_brief":array(STR),"standards_met":BOOL,"checks":array(obj({"id":STR,"passed":BOOL,"reason":STR})),
            "change_id":STR,"evidence_id":STR,"maintenance_cost":MAINTENANCE_COST})
