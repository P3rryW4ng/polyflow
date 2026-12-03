"""User-owned machine-enforceable repository rules."""
from fnmatch import fnmatchcase
from pathlib import Path
from common import WorkflowError, read


def load_policy(config):
    policy=read(Path(config["policy_file"])) if config.get("policy_file") else {}
    if not isinstance(policy,dict) or set(policy)-{"protected_paths","max_changed_files"}:
        raise WorkflowError("不支持的硬性规则字段。")
    patterns=policy.get("protected_paths",[])
    limit=policy.get("max_changed_files",50)
    if (not isinstance(patterns,list) or len(patterns)>100 or any(not isinstance(p,str) or not p.strip() or len(p)>300 for p in patterns)
        or type(limit)!=int or not 1<=limit<=150):
        raise WorkflowError("保护路径或最大变更文件数无效。")
    return {"protected_paths":patterns,"max_changed_files":limit}


def enforce(policy,names):
    paths=set(names)
    if len(paths)>policy["max_changed_files"]:raise WorkflowError("补丁文件数超过用户设置的硬性上限。")
    for name in paths:
        if any(fnmatchcase(name,pattern) for pattern in policy["protected_paths"]):
            raise WorkflowError("修改命中了用户保护的路径："+name)
