"""Set up an installed Polyflow runtime from an approved release and call its CLI."""
import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, build_opener
from uuid import UUID
import zipfile


RELEASES = "https://github.com/P3rryW4ng/polyflow/releases"
MANIFEST = "polyflow-release.json"
VERSION = re.compile(r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}")
SHA256 = re.compile(r"[0-9a-f]{64}")
MAX_KIT = 32 * 1024 * 1024
EMPTY = {"enabled": False, "run_id": None, "active_roles": [],
         "reply": "当前聊天：已关闭\n绑定工单：未绑定\n当前在岗：无"}


class GitHubRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        url = urlsplit(newurl)
        if (url.scheme != "https" or url.netloc not in {
            "github.com", "objects.githubusercontent.com", "release-assets.githubusercontent.com"
        } or (url.netloc == "github.com" and not url.path.startswith("/P3rryW4ng/polyflow/releases/"))):
            raise ValueError("发行文件重定向到了未信任的地址。")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def location(value):
    return Path(value).expanduser().resolve()


def host_chat():
    value = os.environ.get("CODEX_THREAD_ID", "")
    if not value or str(UUID(value)) != value:
        raise ValueError("当前命令缺少有效的 Codex 宿主聊天身份。")
    return value


def fetch(source, limit):
    stream = source.open("rb") if isinstance(source, Path) else build_opener(GitHubRedirect()).open(
        source, timeout=20)
    with stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError("发行文件超过大小上限。")
    return data


def release_record(data):
    if (not isinstance(data, dict) or not VERSION.fullmatch(str(data.get("version", "")))
            or not SHA256.fullmatch(str(data.get("sha256", "")))):
        raise ValueError("发行清单缺少有效的版本或 SHA-256。")
    return {key: data[key] for key in ("version", "sha256")}


def installed(root):
    ref = root / "current.json"
    return release_record(json.loads(ref.read_bytes())) if ref.exists() else None


def runtime_dir(root, release):
    return root / "runtimes" / (release["version"] + "-" + release["sha256"][:16])


def project(root, identity, workspace):
    ref = root / "chats" / (identity + ".json")
    previous = Path(json.loads(ref.read_bytes())["workspace"]) if ref.exists() else None
    target = location(workspace) if workspace else previous or root / "sample" / "project"
    if previous is not None and target != previous:
        raise ValueError("当前聊天已绑定另一项目，请在该项目的聊天中开启。")
    if target == root / "sample" / "project":
        state = root / "sample" / "state"
    else:
        if not target.is_dir():
            raise ValueError("指定的项目目录不存在。")
        state = root / "projects" / hashlib.sha256(os.fsencode(target)).hexdigest()
    return ref, target, state


def plan(root, identity, workspace):
    override = os.environ.get("POLYFLOW_RELEASE_DIR")
    source = location(override) if override else None
    manifest = source / MANIFEST if source is not None else RELEASES + "/latest/download/" + MANIFEST
    release = release_record(json.loads(fetch(manifest, 16384)))
    version = release["version"]
    archive = f"polyflow-{version}.zip"
    package = source / archive if source is not None else f"{RELEASES}/download/v{version}/{archive}"
    current = installed(root)
    action = "install" if current is None else "update"
    if current:
        if tuple(map(int, version.split("."))) < tuple(map(int, current["version"].split("."))):
            raise ValueError("发行源提供的版本早于当前已安装版本。")
        if version == current["version"]:
            if release != current:
                raise ValueError("同版本的发行包摘要与已安装版本不一致。")
            action = "same"
    _, workspace, _ = project(root, identity, workspace)
    return {**release, "action": action, "current_version": current["version"] if current else None,
            "source": str(package), "manifest": str(manifest), "local_release": source is not None,
            "target": str(runtime_dir(root, release)), "workspace": str(workspace), "chat_id": identity}


def write_json(path, data):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as pending:
        pending.write(json.dumps(data, ensure_ascii=False).encode() + b"\n")
    os.replace(pending.name, path)


@contextmanager
def install_lock(root):
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (root / "install.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def unpack(data, target):
    with zipfile.ZipFile(io.BytesIO(data)) as kit:
        entries = kit.infolist()
        if (len(entries) > 256 or sum(item.file_size for item in entries) > MAX_KIT
                or len({item.filename.casefold() for item in entries}) != len(entries)):
            raise ValueError("发行包文件清单无效。")
        for item in entries:
            name = PurePosixPath(item.filename)
            mode = stat.S_IFMT(item.external_attr >> 16)
            if (name.is_absolute() or ".." in name.parts or "\\" in item.filename
                    or name.as_posix() != item.filename or name == PurePosixPath(".")
                    or item.is_dir() or mode not in (0, stat.S_IFREG)):
                raise ValueError("发行包包含无效文件路径或类型。")
            destination = target.joinpath(*name.parts)
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(kit.read(item))


def cli(runtime, *args):
    result = subprocess.run([sys.executable, "-I", str(runtime / "manage.py"), *map(str, args)],
                            capture_output=True, text=True, timeout=90)
    if result.returncode:
        raise ValueError(result.stderr.strip() or "Polyflow CLI 执行失败。")
    return result.stdout


def verify(runtime, version):
    if cli(runtime, "--version").strip() != version:
        raise ValueError("运行时报告的版本与已批准的发行清单不一致。")


def install(release, target):
    source = Path(release["source"]) if release["local_release"] else release["source"]
    data = fetch(source, MAX_KIT)
    if hashlib.sha256(data).hexdigest() != release["sha256"]:
        raise ValueError("发行包 SHA-256 核对失败。")
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".unpack-") as scratch:
        payload = Path(scratch) / "runtime"
        payload.mkdir()
        unpack(data, payload)
        verify(payload, release["version"])
        if not target.exists():
            payload.rename(target)


def sample(root, runtime):
    base = root / "sample"
    if not base.exists():
        with tempfile.TemporaryDirectory(dir=root) as scratch:
            pending = Path(scratch) / "sample"
            pending.mkdir()
            shutil.copytree(runtime / "sample-project", pending / "project")
            shutil.copytree(runtime / "sample-inputs", pending / "inputs")
            shutil.copyfile(runtime / "sample-policy.json", pending / "policy.json")
            pending.rename(base)
    return ("--input-root", base / "inputs", "--policy", base / "policy.json", "--require-red")


def chat(runtime, release, identity, workspace, state, operation, *args):
    result = json.loads(cli(runtime, "--state", state, "chat", operation, *args))
    if (result["chat_id"], result["workspace"], result["version"]) != (identity, str(workspace), release["version"]):
        raise ValueError("运行时回执的聊天、项目或版本与登记不一致。")
    return result


def activate(root, identity, workspace, checksum):
    with install_lock(root):
        release = plan(root, identity, workspace)
        if release["sha256"] != checksum:
            raise ValueError("发行清单已变化，请重新查看安装计划。")
        runtime = Path(release["target"])
        if release["action"] != "same":
            install(release, runtime)
        verify(runtime, release["version"])
        ref, workspace, state = project(root, identity, workspace)
        if not (state / "config.json").exists():
            extra = sample(root, runtime) if workspace == root / "sample" / "project" else ()
            cli(runtime, "--state", state, "init", "--headless", "--workspace", workspace, *extra)
        write_json(ref, {"workspace": str(workspace)})
        result = chat(runtime, release, identity, workspace, state, "on")
        if release["action"] != "same":
            write_json(root / "current.json", release_record(release))
        return {**release, **result}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("check", "activate"):
        command = commands.add_parser(name)
        command.add_argument("--workspace", type=Path)
        if name == "activate":
            command.add_argument("--sha256", required=True)
    commands.add_parser("status")
    commands.add_parser("off")
    commands.add_parser("repair-android")
    start = commands.add_parser("start")
    start.add_argument("--request-id", required=True)
    start.add_argument("--title", default="")
    start.add_argument("--file", action="append", default=[])
    answer = commands.add_parser("answer")
    answer.add_argument("--question-id", required=True)
    answer.add_argument("--answer", required=True)
    args = parser.parse_args()
    root = location(os.environ.get("POLYFLOW_SKILL_HOME", "~/.local/share/polyflow"))
    try:
        identity = host_chat()
        if args.command == "check":
            result = plan(root, identity, args.workspace)
        elif args.command == "activate":
            result = activate(root, identity, args.workspace, args.sha256)
        else:
            release = installed(root)
            ref, workspace, state = project(root, identity, None)
            if release and ref.is_file() and (state / "config.json").is_file():
                request = []
                if args.command == "start":
                    request.extend(("--title="+args.title,"--request-id="+args.request_id))
                    for path in args.file:
                        request.append("--file="+path)
                elif args.command == "answer":
                    request.extend(("--question-id="+args.question_id,"--answer="+args.answer))
                result = chat(runtime_dir(root, release), release, identity, workspace, state,
                              args.command, *request)
            elif args.command in {"start","answer","repair-android"}:
                raise ValueError("当前聊天没有已安装且绑定的 Polyflow 项目，请先发送 $polyflow on。")
            else:
                result = {**EMPTY, "chat_id": identity, "version": release["version"] if release else None}
    except (OSError, ValueError, RuntimeError, KeyError, subprocess.SubprocessError, zipfile.BadZipFile) as exc:
        previous = installed(root) if args.command == "activate" else None
        error = f"本次未开启，保留先前版本 {previous['version']}。{exc}" if previous else str(exc)
        print(json.dumps({"error": error}, ensure_ascii=False))
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
