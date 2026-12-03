"""Prepare a durable, per-project console for the macOS Finder launcher."""

import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import tomllib


SOURCE = Path(__file__).resolve().with_name("Polyflow")
PRIVATE = {"private-roles", "role-docs"}
EXCLUDED = {".git", ".codex", ".claude", ".ssh", ".aws"}
SKIP_COPY = {".DS_Store", "__pycache__"}


def ignore_copy(_directory, names):
    return SKIP_COPY.intersection(names)


def release_id():
    required = ("manage.py", "server.py", "AGENTS.md", "sample-policy.json",
                "sample-project/pyproject.toml", "private-roles/coordinator.md")
    if not all((SOURCE / name).is_file() for name in required) or not (SOURCE / "sample-inputs").is_dir():
        raise ValueError("应用内的 Polyflow 工具包不完整，请重新取得完整的应用。")
    digest = hashlib.sha256()
    for directory, dirs, names in os.walk(SOURCE):
        dirs[:] = sorted(set(dirs) - SKIP_COPY)
        for name in [*dirs, *sorted(set(names) - SKIP_COPY)]:
            file = Path(directory, name)
            if file.is_symlink() or not (file.is_file() or file.is_dir()):
                raise ValueError("应用内的工具包包含不支持的链接或特殊文件。")
            digest.update(os.fsencode(file.relative_to(SOURCE)) + b"\0")
            if file.is_file():
                with file.open("rb") as stream:
                    digest.update(hashlib.file_digest(stream, "sha256").digest())
    return digest.hexdigest()[:24]


def copy_once(source, dest):
    if dest.is_symlink() or (dest.exists() and not dest.is_dir()):
        raise ValueError("持久目录被其他文件占用，请检查 " + str(dest))
    if dest.is_dir():
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".copy-", dir=dest.parent) as staging:
        ready = Path(staging, dest.name)
        shutil.copytree(source, ready, ignore=ignore_copy)
        # Files copied from a read-only distribution must remain editable locally.
        for parent, _, files in os.walk(ready):
            folder = Path(parent)
            folder.chmod(stat.S_IMODE(folder.stat().st_mode) | 0o700)
            for name in files:
                item = folder / name
                item.chmod(stat.S_IMODE(item.stat().st_mode) | 0o600)
        ready.rename(dest)


def validate_project(value, support):
    raw = Path(value)
    if not raw.is_absolute() or not raw.is_dir():
        raise ValueError("请选择已存在的业务项目文件夹，并使用绝对路径。")
    repo = raw.resolve(strict=True)
    if (repo == Path.home().resolve() or support.is_relative_to(repo) or repo.is_relative_to(support)
            or SOURCE.is_relative_to(repo) or repo.is_relative_to(SOURCE)
            or any(p.casefold() in PRIVATE | EXCLUDED or p.casefold().endswith(".app") for p in repo.parts)):
        raise ValueError("请选择独立的业务项目文件夹。工具包、用户主目录、控制台和角色私有目录不能用作项目。")
    if not any(not child.name.startswith(".") and child.name.casefold() not in PRIVATE for child in repo.iterdir()):
        raise ValueError("这个文件夹里没有可见的项目文件，请选择包含业务源码的目录。")
    return repo


def read_console(state, repo, kit):
    console = state / "console"
    config = json.loads((state / "config.json").read_text(encoding="utf-8"))
    with (console / ".codex/config.toml").open("rb") as stream:
        mcp = tomllib.load(stream)["mcp_servers"]["polyflow"]
    if (config.get("workspace") != str(repo) or not (console / "AGENTS.md").is_file()
            or mcp.get("args") != ["-I", str(kit / "server.py")]
            or mcp.get("env", {}).get("POLYFLOW_STATE") != str(state)):
        raise ValueError("该控制台的项目绑定已更改，请检查 " + str(state))
    if not os.access(mcp["command"], os.X_OK) or not (kit / "server.py").is_file():
        raise ValueError("控制台登记的 Python 或工具包已移动，请检查 " + str(state))
    return console


def initialize(kit, state, repo, inputs, demo):
    codex = shutil.which("codex")
    if not codex:
        raise ValueError("没有找到 Codex CLI。请安装 Codex CLI、完成登录，然后重新打开 Polyflow。")
    git = shutil.which("git")
    if (not git or (git == "/usr/bin/git" and sys.platform == "darwin"
                    and subprocess.run(["/usr/bin/xcode-select", "-p"], capture_output=True).returncode)
            or subprocess.run([git, "--version"], capture_output=True).returncode):
        raise ValueError("没有找到可用的 Git。请安装 Git 或 Apple 命令行工具后重试。")

    args = [sys.executable, "-E", "-s", "-B", str(kit / "manage.py"), "init",
            "--state", str(state), "--workspace", str(repo), "--input-root", str(inputs)]
    if demo:
        args.extend(["--policy", str(kit / "sample-policy.json"), "--require-red"])
    env = dict(os.environ, ROLE_CODEX_BIN=codex)
    env.pop("ROLE_CLAUDE_BIN", None)
    result = subprocess.run(args, cwd=kit, env=env, capture_output=True, text=True, timeout=150)
    if result.returncode:
        detail = result.stderr.strip()
        if "模型的后端" in detail:
            raise ValueError("无法取得已登录账号的可用模型。请在终端运行 codex login status 核对登录，"
                             "需要时运行 codex login，然后确认网络可用并重试。")
        raise ValueError("初始化控制台失败。" + ("\n" + detail[:700] if detail else ""))


def prepare(args):
    demo = args == ["demo"]
    if not demo and not (len(args) == 2 and args[0] == "project"):
        raise ValueError("请选择体验示例，或选择自己的业务项目文件夹。")
    home = Path.home()
    support = Path(os.environ.get("POLYFLOW_SUPPORT_ROOT", home / "Library/Application Support/Polyflow"))
    if not support.is_absolute() or support.resolve() in {Path("/"), home.resolve()}:
        raise ValueError("Polyflow 的数据目录须为独立文件夹的绝对路径。")
    support = support.resolve()
    if any(c in str(support) for c in "\r\n"):
        raise ValueError("Polyflow 的数据目录路径不能包含换行符。")
    repo = None if demo else validate_project(args[1], support)
    distribution = release_id()
    example = support / "examples" / distribution
    if demo:
        repo = example / "sample-project"
    key = hashlib.sha256(os.fsencode(repo)).hexdigest()[:24]
    state = support / "projects" / key
    support.mkdir(parents=True, exist_ok=True)
    with (support / ".launcher.lock").open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state.mkdir(parents=True, exist_ok=True)
        pin = state / "launcher-release"
        if pin.exists():
            version = pin.read_text(encoding="ascii").strip()
            if not re.fullmatch(r"[0-9a-f]{24}", version):
                raise ValueError("此项目的工具版本记录无法读取：" + str(pin))
        else:
            version = distribution
        kit = support / "versions" / version / "Polyflow"
        if distribution == version:
            copy_once(SOURCE, kit)
        elif not (kit / "manage.py").is_file():
            raise ValueError("该项目原先使用的工具包已移动，请恢复此版本：" + str(kit))
        if demo:
            for name in ("sample-project", "sample-inputs"):
                copy_once(kit / name, example / name)
        if not pin.exists():
            with tempfile.NamedTemporaryFile("w", dir=state, delete=False) as tmp:
                tmp.write(version + "\n")
            os.replace(tmp.name, pin)
        marker = state / "launcher-ready"
        if not marker.is_file():
            initialize(kit, state, repo, example / "sample-inputs" if demo else repo, demo)
        console = read_console(state, repo, kit)
        if not marker.exists():
            marker.touch()
    return console


if __name__ == "__main__":
    try:
        print(prepare(sys.argv[1:]))
    except subprocess.TimeoutExpired:
        sys.exit("初始化超时。请核对 Codex CLI 的登录状态和网络后重试。")
    except (OSError, KeyError, TypeError, ValueError, RuntimeError) as exc:
        sys.exit("Polyflow 无法打开控制台。\n" + str(exc))
