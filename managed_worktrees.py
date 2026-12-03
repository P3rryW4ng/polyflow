"""Create and retire linked Git checkouts registered to one locked Polyflow job."""
from pathlib import Path
import json
import os
import re
import stat
import uuid

from common import WorkflowError, canonical, git


LEDGER = "worktrees.json"
MARKER = "polyflow-owner"
STAGE = ".ledger-next"
KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
OID = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")


def _git(repo, *args, **kwargs):
    return git(repo, "--no-replace-objects", "-c", "core.untrackedCache=false",
               "-c", "core.filemode=true", "-c", "submodule.recurse=false", *args, **kwargs)


def _read(path):
    if path.resolve() != path or not path.is_file() or path.stat().st_nlink != 1:
        raise WorkflowError("登记文件缺失或经过链接。")
    return path.read_bytes()


def _identity(path):
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or path.resolve() != path:
        raise WorkflowError("工作树目录已被替换或经过链接。")
    return [info.st_dev, info.st_ino, getattr(info, "st_birthtime", None)]


def _root(job, config):
    root = job.parent.parent / "worktrees" / job.name
    if job.resolve() != job or root.resolve() != root:
        raise WorkflowError("工作树登记路径含有符号链接。")
    protected = [config[name] for name in ("workspace", "input_root", "private_root", "standards", "policy_file")
                 if config.get(name)]
    protected.extend(adapter["path"] for adapter in config.get("adapters", ()))
    for value in protected:
        path = Path(value).resolve()
        if root.is_relative_to(path) or path.is_relative_to(root):
            raise WorkflowError("工作树目录与项目或登记的资料路径重叠。")
    return root


def _repository(config, root):
    repo = Path(config["workspace"])
    if repo.resolve() != repo or not (repo / ".git").exists():
        raise WorkflowError("托管工作树需要已登记的 Git 项目根目录。")
    top = os.fsdecode(_git(repo, "rev-parse", "--show-toplevel").stdout.rstrip(b"\n"))
    if Path(top) != repo:
        raise WorkflowError("登记路径须为 Git 工作区根目录。")
    common = Path(os.fsdecode(_git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir").stdout.rstrip(b"\n")))
    _identity(common)
    if common.is_relative_to(root) or root.is_relative_to(common):
        raise WorkflowError("托管工作树目录与 Git 管理目录重叠。")
    return repo, common


def _no_external_filters(repo):
    # Checkout and Git's cleanliness test can both invoke a configured executable.
    filters = _git(repo, "config", "--name-only", "--get-regexp",
                   r"^filter\..*\.(clean|smudge|process)$", check=False)
    if filters.returncode != 1:
        raise WorkflowError("此工作区配置了外部 Git 内容过滤器，无法安全核对工作树。")


def _load(job):
    file = job / LEDGER
    if not os.path.lexists(file):
        return {"format": "polyflow-worktrees-v1", "run_id": job.name, "entries": {}}
    data = json.loads(_read(file))
    if (not isinstance(data, dict) or data.get("format") != "polyflow-worktrees-v1" or data.get("run_id") != job.name
            or not isinstance(data.get("entries"), dict) or not data["entries"] or
            any(not KEY.fullmatch(key) or not isinstance(row, dict) for key, row in data["entries"].items())):
        raise WorkflowError("工作树登记与任务不符。")
    return data


def _stage_header(job):
    return b'{"format":"polyflow-worktrees-v1","run_id":' + canonical(job.name) + b',"entries":'


def _check_stage(stage, header):
    if os.path.lexists(stage):
        content = _read(stage)
        if not content.startswith(header) and not header.startswith(content):
            raise WorkflowError("工作树登记暂存文件的归属不明。")


def _store(job, data):
    # A single recoverable staging slot outside the archive's job directory.
    # A killed writer never introduces an unknown file into the evidence manifest.
    stage = job.parent.parent / "worktrees" / job.name / STAGE
    header = _stage_header(job)
    _check_stage(stage, header)
    flags = os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK
    if not os.path.lexists(stage):
        flags |= os.O_CREAT | os.O_EXCL
    with os.fdopen(os.open(stage, flags, 0o600), "r+b") as tmp:
        info = os.fstat(tmp.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise WorkflowError("工作树暂存文件的类型已改变。")
        tmp.write(header + canonical(data["entries"]) + b"}\n")
        tmp.truncate()
        tmp.flush()
        os.fsync(tmp.fileno())
    os.replace(stage, job / LEDGER)
    fd = os.open(job, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _admin(tree, common):
    prefix = b"gitdir: "
    link = _read(tree / ".git").rstrip(b"\n")
    if not link.startswith(prefix):
        raise WorkflowError("工作目录没有受管的 Git 链接。")
    admin = (tree / os.fsdecode(link[len(prefix):])).absolute()
    # Git can use relative cross-links. Compare their resolved destinations;
    # symlinks in the actual admin directory and its parent are refused.
    admin = Path(os.path.normpath(admin))
    if admin.parent != common / "worktrees":
        raise WorkflowError("工作树属于其他 Git 仓库。")
    _identity(admin)
    backlink = os.fsdecode(_read(admin / "gitdir").rstrip(b"\n"))
    if os.path.normpath(admin / backlink) != str(tree / ".git"):
        raise WorkflowError("工作树与 Git 的登记路径不一致。")
    return admin


def _token(job, key, row):
    return f"polyflow:{job.name}:{key}:{uuid.UUID(row['token'])}".encode("ascii")


def _check_binding(job, key, row, tree, common):
    admin = _admin(tree, common)
    if (row["common"] != _identity(common) or row["tree"] != _identity(tree)
            or row["admin"] != admin.name or row["admin_identity"] != _identity(admin)
            or _read(admin / MARKER) != _token(job, key, row)):
        raise WorkflowError("工作树身份已变化，保留当前位置。")
    return admin


def _has_token(file, token):
    return os.path.lexists(file) and _read(file).rstrip(b"\n") == token


def _remember(admin, token):
    marker = admin / MARKER
    exists = os.path.lexists(marker)
    if exists and _read(marker) == token:
        return
    if not _has_token(admin / "locked", token):
        raise WorkflowError("无法核对创建中的工作树锁。")
    flags = os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK
    if not exists:
        flags |= os.O_CREAT | os.O_EXCL
    with os.fdopen(os.open(marker, flags, 0o600), "r+b") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > len(token)
                or not token.startswith(stream.read(len(token) + 1))):
            raise WorkflowError("工作树的所有权标记不符。")
        stream.seek(0)
        stream.write(token)
        stream.flush()
        os.fsync(stream.fileno())


def _pending_registered(common, tree, token):
    # A linked checkout may have been moved before its ready record was saved.
    registry = common / "worktrees"
    if not os.path.lexists(registry):
        return False
    _identity(registry)
    for admin in registry.iterdir():
        _identity(admin)
        if _has_token(admin / "locked", token) or _has_token(admin / MARKER, token):
            return True
        backlink = admin / "gitdir"
        if os.path.lexists(backlink) and os.path.normpath(admin / os.fsdecode(_read(backlink).rstrip(b"\n"))) == str(tree / ".git"):
            return True
    return False


def create(job, config, key):
    """Called with the job lock. Reusing a key resumes creation or returns that checkout."""
    if not isinstance(key, str) or not KEY.fullmatch(key):
        raise WorkflowError("工作树名称请使用 1–64 个字母、数字、下划线或连字符，以字母或数字开头。")
    root = _root(job, config)
    repo, common = _repository(config, root)
    _no_external_filters(repo)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    tree = root / key
    ledger = _load(job)
    row = ledger["entries"].get(key)
    if row is None:
        if os.path.lexists(tree):
            raise WorkflowError("工作树路径已有内容，无法作为新任务资源登记。")
        base = _git(repo, "rev-parse", "--verify", "HEAD^{commit}").stdout.decode().strip()
        if not OID.fullmatch(base):
            raise WorkflowError("Git 项目尚无可用的基线提交。")
        row = {"token": uuid.uuid4().hex, "common": _identity(common), "base_commit": base}
        ledger["entries"][key] = row
        _store(job, ledger)
    if row["common"] != _identity(common):
        raise WorkflowError("登记的 Git 仓库已更换。")
    token = _token(job, key, row)
    if "admin" not in row:
        if not os.path.lexists(tree):
            if _pending_registered(common, tree, token):
                raise WorkflowError("创建中的工作树已移动或仍保留 Git 登记。")
            # Git writes this one-use creation token in the linked admin entry.
            # A retry cannot adopt an independently created checkout at this path.
            _git(repo, "worktree", "add", "--detach", "--lock", "--reason", token.decode(),
                 "--", str(tree), row["base_commit"])
        admin = _admin(tree, common)
        if not _has_token(admin / "locked", token):
            raise WorkflowError("无法核对工作树的创建凭据。")
        _remember(admin, token)
        row.update(admin=admin.name, admin_identity=_identity(admin), tree=_identity(tree))
        _store(job, ledger)
    admin = _check_binding(job, key, row, tree, common)
    if _has_token(admin / "locked", token):
        _git(repo, "worktree", "unlock", "--", str(tree))
    return {"run_id": job.name, "key": key, "path": str(tree), "base_commit": row["base_commit"]}


def _protected_changes(tree, admin, release, token):
    if ((os.path.lexists(admin / "locked") and not _has_token(admin / "locked", token)) or
            any(os.path.lexists(admin / name) for name in ("index.lock", "HEAD.lock", "rebase-apply",
                "rebase-merge", "sequencer", "MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "BISECT_START"))):
        return "工作树已锁定或有 Git 操作尚未结束。"
    top = os.fsdecode(_git(tree, "rev-parse", "--show-toplevel").stdout.rstrip(b"\n"))
    if Path(top) != tree:
        return "Git 的有效工作目录已改变。"
    _no_external_filters(tree)
    # Skip-worktree and assume-unchanged can hide edits even from git status.
    index = _git(tree, "ls-files", "-v", "--stage", "-z").stdout.split(b"\0")
    for entry in filter(None, index):
        flag, mode, _ = entry.split(b" ", 2)
        if flag != b"H":
            return "索引标记可能隐藏本地改动。"
        if mode == b"160000":
            return "工作树包含子模块，保留供人工处理。"
    status = _git(tree, "status", "--porcelain=v1", "-z", "--untracked-files=all",
                  "--ignored=matching", "--ignore-submodules=none")
    if status.stdout:
        return "存在已暂存、未暂存、未跟踪或被忽略的文件。"
    # A second repository inside an already tracked directory can be invisible
    # to the outer Git status. Its .git metadata belongs to that repository.
    def raise_walk_error(error):
        raise error
    device = tree.stat().st_dev
    for folder, dirs, files in os.walk(tree, followlinks=False, onerror=raise_walk_error):
        if Path(folder) != tree and ".git" in dirs + files:
            return "工作树中还有独立的 Git 仓库。"
        if any((Path(folder) / name).lstat().st_dev != device for name in dirs + files):
            return "工作树中还有挂载的文件或目录。"
    if not OID.fullmatch(release):
        raise WorkflowError("需要可核对的发布提交。")
    # A clean detached checkout can still hold the only reference to a commit,
    # including a checkpoint later moved off HEAD. Check its whole HEAD reflog.
    heads = _git(tree, "rev-parse", "--verify", "HEAD^{commit}").stdout.splitlines()
    heads += _git(tree, "reflog", "show", "--format=%H", "HEAD").stdout.splitlines()
    retained = _git(tree, "for-each-ref", "--format=%(objectname)", "refs/heads").stdout.splitlines()
    revisions = list(dict.fromkeys(heads)) + [b"^" + oid for oid in [release.encode(), *retained]]
    unique = _git(tree, "rev-list", "--max-count=1", "--stdin", data=b"\n".join(revisions) + b"\n")
    if unique.stdout:
        return "该工作树有提交尚未保存在发布版本或本地分支中。"
    return None


def _action(job, key, row, root, repo, common, release, remove):
    tree = root / key
    if row["common"] != _identity(common):
        raise WorkflowError("登记的 Git 仓库已更换。")
    admin_name = row.get("admin")
    if admin_name is not None and (not isinstance(admin_name, str) or Path(admin_name).name != admin_name
                                   or admin_name in {"", ".", ".."}):
        raise WorkflowError("工作树登记无效。")
    token = _token(job, key, row)
    if not os.path.lexists(tree):
        previous = common / "worktrees" / admin_name if admin_name else None
        # Git can recycle an admin basename for an unrelated worktree after
        # ours was removed. A moved original retains its identity or owner token.
        if ((previous is not None and os.path.lexists(previous) and _identity(previous) == row["admin_identity"])
                or _pending_registered(common, tree, token)):
            raise WorkflowError("登记的工作树已移动、缺失或仍保留 Git 登记。")
        return "absent", "该工作树已移除。"
    if admin_name:
        admin = _check_binding(job, key, row, tree, common)
    else:
        admin = _admin(tree, common)
        if not (_has_token(admin / "locked", token) or _has_token(admin / MARKER, token)):
            raise WorkflowError("无法核对工作树的创建凭据。")
        # In-memory binding used only for this check. The frozen ledger remains unchanged.
        row = dict(row, admin=admin.name, admin_identity=_identity(admin), tree=_identity(tree))
    reason = _protected_changes(tree, admin, release, token)
    if reason:
        return "keep", reason
    if not remove:
        return "remove", "归属于本单，工作树干净且提交已保存。"
    if _has_token(admin / "locked", token):
        _remember(admin, token)
        _check_binding(job, key, row, tree, common)
        _git(repo, "worktree", "unlock", "--", str(tree))
    _check_binding(job, key, row, tree, common)
    # Git performs its own final lock/dirty check. No --force, --prune or branch deletion.
    _git(repo, "worktree", "remove", "--", str(tree))
    return "removed", "已清理本单工作树。"


def _worktrees(job, config, commit, remove):
    entries = _load(job)["entries"]
    if not entries:
        return []
    root = _root(job, config)
    repo, common = _repository(config, root)
    results = []
    for key, row in sorted(entries.items()):
        try:
            action, reason = _action(job, key, row, root, repo, common, commit, remove)
        except (ValueError, OSError, KeyError, TypeError) as exc:
            action = "keep"
            reason = str(exc) if isinstance(exc, WorkflowError) else "无法核对工作树身份或状态，保留待查。"
        results.append({"key": key, "path": str(root / key), "action": action, "reason": reason})
    if remove and all(item["action"] != "keep" for item in results):
        try:
            stage = root / STAGE
            if os.path.lexists(stage) and _read(stage).startswith(_stage_header(job)):
                stage.unlink()
            root.rmdir()  # Never traverse or delete extra files in the resource directory.
        except (OSError, WorkflowError):
            pass
    return results


def preview(job, config, commit):
    return _worktrees(job, config, commit, False)


def cleanup(job, config, commit):
    return _worktrees(job, config, commit, True)
