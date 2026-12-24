"""Validate an operator-registered offline Gradle environment against the Git baseline."""
import hashlib
import os
from pathlib import Path, PurePosixPath
import re
import subprocess

if __package__:
    from .android_discovery import DiscoveryError, git
else:
    from android_discovery import DiscoveryError, git


SHA = re.compile(r"[0-9a-f]{40}")


def relative_path(value):
    if not isinstance(value, str) or not re.fullmatch(r"[.A-Za-z0-9_/-]{1,240}", value):
        raise DiscoveryError("Gradle 环境路径需要相对于项目根。")
    path = PurePosixPath(value)
    if path.is_absolute() or str(path) != value or not path.parts or any(p in {".", "..", ".git"} for p in path.parts):
        raise DiscoveryError("Gradle 环境路径超出项目范围：" + value)
    return value


def within(repo, path):
    child = repo / relative_path(path)
    if child.resolve() != child:
        raise DiscoveryError("Gradle 环境路径不能包含符号链接：" + path)
    return child


def validate(profile):
    required = {"properties", "checkout", "git_bin", "source", "timeout_seconds", "generated_files"}
    if not isinstance(profile, dict) or set(profile) != required:
        raise DiscoveryError("Gradle 项目环境需要属性、本地锁定仓库、Git、来源、超时和生成文件清单。")
    properties = profile["properties"]
    if (not isinstance(properties, dict) or not 1 <= len(properties) <= 12
            or any(not isinstance(name, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,63}", name)
                   or re.search(r"token|password|secret|credential|key", name, re.I)
                   or not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,120}", value)
                   for name, value in properties.items())):
        raise DiscoveryError("Gradle 项目属性需要非凭证的简单名称和值。")
    checkout = profile["checkout"]
    if not isinstance(checkout, dict) or set(checkout) != {"path", "lockfile", "key"}:
        raise DiscoveryError("Gradle 本地锁定仓库需要路径、锁文件和锁键。")
    relative_path(checkout["path"])
    relative_path(checkout["lockfile"])
    if not isinstance(checkout["key"], str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", checkout["key"]):
        raise DiscoveryError("Gradle 本地依赖的锁键无效。")
    generated = profile["generated_files"]
    if not isinstance(generated, dict) or len(generated) > 12:
        raise DiscoveryError("Gradle 生成文件须提供路径到 SHA-256 的清单。")
    for path, digest in generated.items():
        relative_path(path)
        if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise DiscoveryError("Gradle 生成文件的 SHA-256 无效：" + path)
    source = profile["source"]
    if not isinstance(source, str) or not source.strip() or len(source) > 300 or any(c in source for c in "\r\n"):
        raise DiscoveryError("Gradle 项目环境须说明登记来源。")
    limit = profile["timeout_seconds"]
    if type(limit) is not int or not 30 <= limit <= 1200:
        raise DiscoveryError("Gradle 项目超时须为 30 到 1200 秒。")
    binary = profile["git_bin"]
    if (not isinstance(binary, str) or not Path(binary).is_absolute() or Path(binary).name != "git"
            or Path(binary).resolve() != Path(binary) or not os.access(binary, os.X_OK)
            or not Path(binary).is_file()):
        raise DiscoveryError("Gradle 离线 Git 需要直接指向本机的 Git 二进制。")
    return profile


def _ignored(repo, base, path):
    if git(repo, "ls-tree", base, "--", path) or not git(repo, "check-ignore", "--", path, allowed=(0, 1)):
        raise DiscoveryError("Gradle 本地输入需要是 Git 基线外的忽略路径：" + path)


def resolve(repo, base, profile):
    profile = validate(profile)
    checkout = profile["checkout"]
    name, lockfile, key = (checkout[k] for k in ("path", "lockfile", "key"))
    lock = git(repo, "show", f"{base}:{lockfile}")
    entries = [line.split("=", 1)[1].strip() for line in lock.decode().splitlines()
               if line.startswith(key + "=")]
    if len(entries) != 1 or not SHA.fullmatch(entries[0]):
        raise DiscoveryError("Gradle 基线锁文件缺少唯一有效的提交：" + lockfile + " / " + key)
    commit = entries[0]
    if within(repo, lockfile).read_bytes() != lock:
        raise DiscoveryError("Gradle 项目的锁文件与固定基线不同：" + lockfile)
    _ignored(repo, base, name)
    dependency = within(repo, name)
    if not (dependency / ".git").is_dir() or (dependency / ".git").is_symlink():
        raise DiscoveryError("缺少独立的 Gradle 本地锁定 Git checkout：" + name)
    if (git(dependency, "rev-parse", "--show-toplevel").decode().strip() != str(dependency)
            or git(dependency, "rev-parse", "HEAD").decode().strip() != commit
            or git(dependency, "status", "--porcelain=v1", "--untracked-files=all")):
        raise DiscoveryError("Gradle 本地依赖不干净或 HEAD 与锁不符：" + name + "，预期 " + commit)
    for path, digest in profile["generated_files"].items():
        _ignored(repo, base, path)
        generated = within(repo, path)
        _checked_file(generated, digest, path)
    return {"source":profile["source"], "properties":profile["properties"], "timeout_seconds":profile["timeout_seconds"],
            "checkout":{**checkout, "commit":commit, "lock_sha256":hashlib.sha256(lock).hexdigest()},
            "generated_files":profile["generated_files"]}


def _checked_file(path, digest, name):
    if not path.is_file() or path.stat().st_size > 1_000_000:
        raise DiscoveryError("Gradle 生成文件缺失或超出允许大小：" + name)
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != digest:
        raise DiscoveryError("Gradle 生成文件与登记摘要不符：" + name)
    return data


def seed(repo, workspace, environment):
    dependency = environment["checkout"]
    path = dependency["path"]
    revision = dependency["commit"]
    local, dest = within(repo, path), within(workspace, path)
    lockfile = within(workspace, dependency["lockfile"])
    if hashlib.sha256(lockfile.read_bytes()).hexdigest() != dependency["lock_sha256"]:
        raise DiscoveryError("Gradle 快照的锁文件与登记证据不同。")
    if git(local, "rev-parse", "HEAD").decode().strip() != revision:
        raise DiscoveryError("Gradle 本地依赖 HEAD 在执行前发生变化：" + path)
    dest.mkdir(parents=True)
    git(dest, "init", "--quiet", "--template=")
    git(dest, "-c", "protocol.file.allow=always", "fetch", "--quiet", "--depth=1", "--no-tags",
        "--no-recurse-submodules", str(local), revision)
    git(dest, "checkout", "--detach", "--quiet", "FETCH_HEAD")
    if git(dest, "rev-parse", "HEAD").decode().strip() != revision or git(dest, "remote"):
        raise DiscoveryError("Gradle 临时 checkout 未对齐到锁定提交：" + path)
    for name, digest in environment["generated_files"].items():
        data = _checked_file(within(repo, name), digest, name)
        generated = within(workspace, name)
        generated.parent.mkdir(parents=True, exist_ok=True)
        with generated.open("xb") as stream:
            stream.write(data)


def sandbox_git(prefix, workspace, binary, environment, project):
    dependency = project["checkout"]
    revision = dependency["commit"]
    checkout = within(workspace, dependency["path"])
    commands = [(["rev-parse", "--verify", "--quiet", revision+"^{commit}"], revision),
                (["rev-parse", "HEAD"], revision), (["status", "--porcelain"], "")]
    for arguments, expected in commands:
        result = subprocess.run([*prefix, str(binary), "-C", str(checkout), *arguments], cwd=workspace,
                                env=environment, text=True, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, timeout=20)
        if result.returncode != 0 or result.stdout.strip() != expected:
            raise DiscoveryError("Gradle 沙箱内 Git 检查失败：" + " ".join(arguments))
