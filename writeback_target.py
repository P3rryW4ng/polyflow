"""Keep a console's optional write-back clone separate from the job's original project."""
import os
from pathlib import Path

from common import HERE, WorkflowError, git


def copy_binding(path, state, config):
    root = Path(path).expanduser().resolve(strict=True)
    source = Path(config["workspace"]).resolve()
    protected = (source, state, Path(config["input_root"]).resolve(),
                 Path(config.get("private_root", HERE / "private-roles")).resolve())
    if any(root.is_relative_to(p) or p.is_relative_to(root) for p in protected):
        raise WorkflowError("写回副本须与原工作区、工单状态和共享资料目录分开。")
    metadata = root / ".git"
    if not metadata.is_dir() or metadata.is_symlink():
        raise WorkflowError("写回副本须是具有独立 .git 目录的 Git 克隆。")
    top = git(root, "rev-parse", "--show-toplevel").stdout.decode().strip()
    common = git(root, "rev-parse", "--path-format=absolute", "--git-common-dir").stdout.decode().strip()
    if (Path(top).resolve() != root or Path(common).resolve() != metadata or
            os.path.lexists(metadata / "objects/info/alternates")):
        raise WorkflowError("写回副本不能共用工作树或 Git 对象库。")
    if (source / ".git").exists():
        origin = git(source, "rev-parse", "--path-format=absolute", "--git-common-dir").stdout.decode().strip()
        if metadata.samefile(origin):
            raise WorkflowError("写回副本不能与原工作区共用 Git 目录。")
    identity = metadata.stat()
    return {"path": str(root), "git_device": identity.st_dev, "git_inode": identity.st_ino}


def resolve_target(state, config, job, version):
    """Read the target from local registration, never from the job request or MCP arguments."""
    if "writeback_copy" not in config:
        folder = job if version == 1 else job / f"revision-v{version}"
        return Path(config["workspace"]), folder / "artifacts", "workspace"
    record = config["writeback_copy"]
    if not isinstance(record, dict) or not isinstance(record.get("path"), str):
        raise WorkflowError("控制台的写回副本登记无效。")
    if copy_binding(record["path"], state, config) != record:
        raise WorkflowError("写回副本在登记后已被替换，请重新登记新的控制台。")
    receipts = state / "writebacks" / job.name / f"v{version}"
    if receipts.resolve() != receipts:
        raise WorkflowError("写回副本的回执目录含有符号链接。")
    return Path(record["path"]), receipts, "copy"
