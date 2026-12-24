"""Set up an installed Polyflow runtime from an approved release and call its CLI."""
import argparse
from contextlib import contextmanager, nullcontext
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
import time
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, build_opener
from uuid import UUID
import zipfile


RELEASES = "https://github.com/P3rryW4ng/polyflow/releases"
MANIFEST = "polyflow-release.json"
VERSION = re.compile(r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}")
SHA256 = re.compile(r"[0-9a-f]{64}")
MAX_KIT = 32 * 1024 * 1024
IMPACT_PREVIEW = "impact-preview"
# The standalone Skill has no runtime to import when it first selects a workspace.
PROJECT_MARKERS = ("settings.gradle", "settings.gradle.kts", "build.gradle", "build.gradle.kts",
                   "pom.xml", "go.mod", "go.work", "Cargo.toml", "package.json",
                   "pyproject.toml", "setup.py", "setup.cfg", "requirements.txt")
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


def current_project(root):
    """Recognize only the chat's working directory, without traversing a repository or running its code."""
    folder = Path.cwd().resolve()
    if (folder in (Path.home().resolve(), folder.parent) or folder.is_relative_to(root)
            or root.is_relative_to(folder) or any(part.casefold() in {
                ".git", ".codex", ".claude", "private-roles", "role-docs"} for part in folder.parts)):
        return None
    git = folder / ".git"
    if not git.is_symlink() and (git.is_dir() or git.is_file()):
        return folder
    for name in PROJECT_MARKERS:
        marker = folder / name
        if not marker.is_symlink() and marker.is_file():
            return folder
    tests = folder / "tests"
    if not tests.is_symlink() and tests.is_dir() and any(
            not path.is_symlink() and path.is_file() for path in tests.glob("test_*.py")):
        return folder
    return None


def project(root, identity, workspace, *, discover=False):
    ref = root / "chats" / (identity + ".json")
    previous, preview_only = None, False
    if ref.exists():
        record = json.loads(ref.read_bytes())
        if not isinstance(record, dict) or type(record.get("preview_only", False)) is not bool:
            raise ValueError("当前聊天的只读预览设置无效，已停止派单。")
        previous = Path(record["workspace"])
        preview_only = record.get("preview_only", False)
    target = location(workspace) if workspace else previous
    if previous is not None and target != previous:
        raise ValueError("当前聊天已绑定另一项目，请在该项目的聊天中开启。")
    if target is None and discover:
        target = current_project(root)
    if target is None:
        target = root / "sample" / "project"
    if target == root / "sample" / "project":
        state = root / "sample" / "state"
    else:
        if not target.is_dir():
            raise ValueError("指定的项目目录不存在。")
        state = root / "projects" / hashlib.sha256(os.fsencode(target)).hexdigest()
    return ref, target, state, preview_only


def plan(root, identity, workspace, writeback_copy=None):
    _, workspace, state, _ = project(root, identity, workspace, discover=True)
    selection = {}
    if writeback_copy is not None:
        if not writeback_copy.is_absolute():
            raise ValueError("--writeback-copy 须为已有独立 Git 副本的绝对路径。")
        target = writeback_copy.resolve(strict=True)
        if target.is_relative_to(workspace) or workspace.is_relative_to(target):
            raise ValueError("写回副本须与原工作区分开。")
        if not (target / ".git").is_dir() or (target / ".git").is_symlink():
            raise ValueError("写回副本须有独立的 .git 目录。")
        config = state / "config.json"
        if config.is_file():
            previous = json.loads(config.read_bytes()).get("writeback_copy")
            if previous is not None and previous["path"] != str(target):
                raise ValueError("该项目已登记其他写回副本，不能更换目标。")
        selection["writeback_copy"] = str(target)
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
    return {**release, **selection, "action": action, "current_version": current["version"] if current else None,
            "source": str(package), "manifest": str(manifest), "local_release": source is not None,
            "target": str(runtime_dir(root, release)), "workspace": str(workspace), "chat_id": identity}


def write_json(path, data):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as pending:
        pending.write(json.dumps(data, ensure_ascii=False).encode() + b"\n")
    os.replace(pending.name, path)


@contextmanager
def install_lock(root, *, shared=False):
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (root / "install.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_SH if shared else fcntl.LOCK_EX)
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


def cli(runtime, *args, timeout=90):
    result = subprocess.run([sys.executable, "-I", str(runtime / "manage.py"), *map(str, args)],
                            capture_output=True, text=True, timeout=timeout)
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
    # Let the runtime finish recording write-back and its individually timed regression steps.
    result = json.loads(cli(runtime, "--state", state, "chat", operation, *args,
                            timeout=None if operation in ("confirm-copy", "retry-copy") else 90))
    if (result["chat_id"], result["workspace"], result["version"]) != (identity, str(workspace), release["version"]):
        raise ValueError("运行时回执的聊天、项目或版本与登记不一致。")
    return result


def show_mode(result, preview_only):
    result["preview_only"] = preview_only
    if result.get("can_resume_coordinator") is True:
        attempt = result.get("coordinator_attempt")
        if result.get("enabled") is True and not preview_only and type(attempt) is int and attempt > 0:
            result["reply"] += f"\n协调者第 {attempt} 轮已停止。如需继续，请回复「确认在原单重试协调者」。"
        else:
            result["can_resume_coordinator"] = False
    if preview_only:
        result["reply"] += "\n本聊天新工单：只读影响预览，不自动开发。"
        if (result.get("automatic") or result.get("workflow") != IMPACT_PREVIEW) and any(
                result.get(key) for key in ("pending_question", "can_resume_graph", "can_repair_android_review")):
            result["reply"] += "\n本模式下无法答复或重试开发单。"
    elif result.get("workflow") == IMPACT_PREVIEW:
        result["reply"] += "\n本聊天新工单：默认派单。"
    if result.get("enabled") and not preview_only and result.get("connection") == "available":
        result["reply"] += "\n自动模式：可直接发送需求文档，交付前在本聊天通知验收，不自动写回。"
    return result


def activate(root, identity, workspace, checksum, preview_only=None, writeback_copy=None):
    with install_lock(root):
        release = plan(root, identity, workspace, writeback_copy)
        if release["sha256"] != checksum:
            raise ValueError("发行清单已变化，请重新查看安装计划。")
        runtime = Path(release["target"])
        if release["action"] != "same":
            install(release, runtime)
        verify(runtime, release["version"])
        ref, workspace, state, previous_mode = project(root, identity, release["workspace"])
        if preview_only is None:
            preview_only = previous_mode
        if writeback_copy is not None or not (state / "config.json").exists():
            extra = sample(root, runtime) if workspace == root / "sample" / "project" else ()
            if writeback_copy is not None:
                extra += ("--writeback-copy", release["writeback_copy"])
            cli(runtime, "--state", state, "init", "--headless", "--workspace", workspace, *extra)
        result = chat(runtime, release, identity, workspace, state, "on")
        write_json(ref, {"workspace": str(workspace), "preview_only": preview_only})
        if release["action"] != "same":
            write_json(root / "current.json", release_record(release))
        if previous_mode and not preview_only:
            result["reply"] += "\n本聊天新工单已恢复默认派单。"
        if writeback_copy is not None:
            result["reply"] += "\n已登记写回副本：" + release["writeback_copy"]
        return show_mode({**release, **result}, preview_only)


def start_arguments(args, preview_only):
    if len(args.workflow) > 1:
        raise ValueError("一次派单只能指定一个 workflow。")
    workflow = args.workflow[0] if args.workflow else None
    if preview_only or workflow == IMPACT_PREVIEW:
        if workflow not in (None, IMPACT_PREVIEW) or args.graph_concurrency is not None:
            raise ValueError("只读影响预览不能与开发流程或依赖图调度同时使用。")
        workflow = IMPACT_PREVIEW
    elif workflow is None and args.file and not args.title.strip() and args.graph_concurrency is None:
        workflow = "auto"
    if workflow == "auto" and args.graph_concurrency is not None:
        raise ValueError("自动派单不能与依赖图调度同时使用。")
    request = ["--title="+args.title, "--request-id="+args.request_id]
    if workflow is not None:
        request.append("--workflow="+workflow)
    if args.graph_concurrency is not None:
        request.append(f"--graph-concurrency={args.graph_concurrency}")
    request.extend("--file="+path for path in args.file)
    return request


def bound_command(root, identity, args):
    release = installed(root)
    ref, workspace, state, preview_only = project(root, identity, None)
    if not (release and ref.is_file() and (state / "config.json").is_file()):
        if args.command in {"status", "off"}:
            return {**EMPTY, "chat_id": identity, "version": release["version"] if release else None}
        raise ValueError("当前聊天没有已安装且绑定的 Polyflow 项目，请先发送 $polyflow on。")

    runtime = runtime_dir(root, release)
    if preview_only and args.command in ("resume-graph", "resume-coordinator", "repair-android", "continue-offline"):
        raise ValueError("当前聊天仅限只读影响预览，不能继续开发。")
    request = []
    if args.command == "start":
        request = start_arguments(args, preview_only)
    elif args.command == "set-role-strategy":
        request = ["--role="+args.role, "--strategy="+args.strategy]
    elif args.command == "confirm-preview":
        if len(args.run_id) != 1 or len(args.preview_id) != 1:
            raise ValueError("确认预览须各提供一次 --run-id 和 --preview-id。")
        request = ["--run-id="+args.run_id[0], "--preview-id="+args.preview_id[0]]
    elif args.command in ("preview-copy", "confirm-copy", "retry-copy", "resume-coordinator", "continue-offline"):
        if len(args.run_id) != 1:
            raise ValueError("须提供一次 --run-id。")
        request = ["--run-id="+args.run_id[0]]
        if args.command == "continue-offline" and args.expected_attempt is not None:
            request.append(f"--expected-attempt={args.expected_attempt}")
        if args.command == "resume-coordinator":
            if len(args.expected_attempt) != 1 or args.expected_attempt[0] < 1:
                raise ValueError("重试协调者须提供一次 --expected-attempt，轮号须为正整数。")
            request.append(f"--expected-attempt={args.expected_attempt[0]}")
        if args.command in ("confirm-copy", "retry-copy"):
            if len(args.approval_id) != 1:
                raise ValueError("须提供一次 --approval-id。")
            request.append("--approval-id="+args.approval_id[0])
        if args.command == "retry-copy":
            if len(args.expected_attempt) != 1 or args.expected_attempt[0] < 1:
                raise ValueError("继续副本回归须提供一次 --expected-attempt，轮号须为正整数。")
            request.append(f"--expected-attempt={args.expected_attempt[0]}")
    elif args.command == "answer":
        if preview_only:
            bound = chat(runtime, release, identity, workspace, state, "status")
            if (bound.get("automatic") or bound.get("workflow") != IMPACT_PREVIEW or bound.get("impact_confirmation") or
                    bound.get("pending_question", {}).get("question_id") != args.question_id):
                raise ValueError("只读模式只能答复当前预览工单的待澄清问题。")
        request = ["--question-id="+args.question_id, "--answer="+args.answer]
    elif args.command in ("repair-android", "resume-graph") and args.expected_attempt is not None:
        request.append(f"--expected-attempt={args.expected_attempt}")
    result = chat(runtime, release, identity, workspace, state, args.command, *request)
    if args.command in ("resume-coordinator", "continue-offline") and result["run_id"] != args.run_id[0]:
        raise ValueError("续办回执的工单号与原单不一致。")
    if args.command == "continue-offline":
        result["reply"] = f"绑定工单：{result['run_id']}\n" + result["handoff"]["reply"]
        return result
    if args.command in ("preview-copy", "confirm-copy", "retry-copy"):
        if (result["run_id"] != args.run_id[0] or result["writeback_target"]["kind"] != "copy"
                or args.command != "preview-copy" and result["approval_id"] != args.approval_id[0]):
            raise ValueError("回执与所选工单、副本或确认标识不一致。")
        if args.command == "retry-copy":
            regression = result.get("regression")
            if (not isinstance(regression, dict) or regression.get("approval_id") != result["approval_id"]
                    or type(regression.get("attempt")) is not int or regression["attempt"] < 1):
                raise ValueError("副本回归回执缺少可核对的确认标识或轮号。")
        return result
    if args.command == "confirm-preview":
        confirmation = result.get("impact_confirmation")
        if (result["run_id"] != args.run_id[0] or
                confirmation and confirmation.get("preview_id") != args.preview_id[0]):
            raise ValueError("确认回执与所展示的预览不一致。")
        detail = result.get("handoff", {}).get("reply") or f"预览确认已受理，工单状态：{result['state']}"
        result["reply"] = f"绑定工单：{result['run_id']}\n" + detail
        return show_mode(result, preview_only)
    return show_mode(result, preview_only) if args.command == "status" else result


def _updates(result, after):
    # The cursor belongs to this observer. Reading status never consumes an event.
    if not result["enabled"]:
        return {**{k:result[k] for k in ("run_id","job_state","enabled","chat_id")},
                "notifications":[], "cursor":after}
    progress = result.get("progress")
    if progress is None:
        if after and result["job_state"] != "archived":
            raise ValueError("当前工单缺少进度记录，不能沿用这个游标。")
        return {**result, "notifications": [], "cursor": after}
    events, cursor = progress["events"], progress["cursor"]
    if (cursor != len(events) or after > cursor or
            any(e["seq"] != i for i,e in enumerate(events, 1))):
        raise ValueError("进度游标与当前工单不一致。")
    # Only send new public events to the host model. Omit earlier events on every poll.
    updates = {"notifications":events[after:], "cursor":cursor}
    if result["job_state"] == "running":
        return {**{key:result[key] for key in ("run_id","job_state","enabled","active_roles","chat_id")},
                **updates}
    return {**result, **updates, "progress":{k:v for k,v in progress.items() if k != "events"}}


def wait_for_job(root, identity, run_ids, after=None):
    if after is not None and (type(after) is not int or after < 0):
        raise ValueError("--after 须为非负整数。")
    try:
        run_id, = run_ids
        if str(UUID(run_id)) != run_id:
            raise ValueError
    except ValueError:
        raise ValueError("请提供一次 --run-id 和当前工单的完整 UUID。") from None
    deadline = time.monotonic() + 35
    status = argparse.Namespace(command="status")
    while True:
        # Each status call reads the current binding and releases its chat lock before sleep.
        result = bound_command(root, identity, status)
        if result["run_id"] != run_id:
            raise ValueError("当前聊天绑定的工单与等待的工单不一致。")
        remaining = deadline - time.monotonic()
        if after is not None:
            result = _updates(result, after)
            if result["notifications"] or not result["enabled"]:
                return result
        if result["job_state"] != "running" or remaining <= 0:
            return result
        time.sleep(min(0.5 if after is not None else 2, remaining))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("check", "activate"):
        command = commands.add_parser(name)
        command.add_argument("--workspace", type=Path)
        command.add_argument("--writeback-copy", type=Path, action="append", help="已有独立 Git 副本的绝对路径")
        if name == "activate":
            command.add_argument("--sha256", required=True)
            modes = command.add_mutually_exclusive_group()
            modes.add_argument("--preview-only", action="store_true", default=None,
                               help="本聊天新单只预览影响，不派开发")
            modes.add_argument("--no-preview-only", action="store_false", dest="preview_only",
                               help="本聊天恢复默认派单")
    commands.add_parser("status")
    wait = commands.add_parser("wait")
    wait.add_argument("--run-id", action="append", required=True, help="当前聊天已绑定的工单号")
    commands.add_parser("off")
    wait.add_argument("--after", type=int, help="只读等待该工单在指定序号之后的进度通知。")
    commands.add_parser("roles")
    strategy = commands.add_parser("set-role-strategy")
    strategy.add_argument("role")
    strategy.add_argument("strategy")
    repair = commands.add_parser("repair-android")
    repair.add_argument("--expected-attempt", type=int, help="继续修复所依据的 Android 执行轮号，默认为 1")
    resume = commands.add_parser("resume-graph")
    resume.add_argument("--expected-attempt", type=int, required=True)
    coordinator = commands.add_parser("resume-coordinator")
    coordinator.add_argument("--run-id", action="append", required=True, help="当前聊天已展示的原工单号")
    coordinator.add_argument("--expected-attempt", type=int, action="append", required=True,
                             help="当前聊天已展示的协调者轮号 coordinator_attempt")
    offline = commands.add_parser("continue-offline")
    offline.add_argument("--run-id", action="append", required=True)
    offline.add_argument("--expected-attempt", type=int)
    start = commands.add_parser("start")
    start.add_argument("--request-id", required=True)
    start.add_argument("--workflow", choices=("auto", "feature", "bugfix", IMPACT_PREVIEW), action="append", default=[])
    start.add_argument("--graph-concurrency", type=int, choices=(1,2))
    start.add_argument("--title", default="")
    start.add_argument("--file", action="append", default=[])
    answer = commands.add_parser("answer")
    answer.add_argument("--question-id", required=True)
    answer.add_argument("--answer", required=True)
    confirm = commands.add_parser("confirm-preview")
    confirm.add_argument("--run-id", action="append", required=True, help="已展示的预览工单号")
    confirm.add_argument("--preview-id", action="append", required=True, help="该次预览的完整标识")
    for name in ("preview-copy", "confirm-copy", "retry-copy"):
        command = commands.add_parser(name)
        command.add_argument("--run-id", action="append", required=True, help="已展示的工单号")
        if name in ("confirm-copy", "retry-copy"):
            command.add_argument("--approval-id", action="append", required=True, help="已展示的副本写回确认标识")
        if name == "retry-copy":
            command.add_argument("--expected-attempt", action="append", type=int, required=True,
                                 help="已展示的副本回归失败轮号")
    args = parser.parse_args()
    root = location(os.environ.get("POLYFLOW_SKILL_HOME", "~/.local/share/polyflow"))
    try:
        identity = host_chat()
        if args.command in ("check", "activate"):
            if len(args.writeback_copy or []) > 1:
                raise ValueError("一次只能登记一个 --writeback-copy。")
            writeback_copy = args.writeback_copy[0] if args.writeback_copy else None
        if args.command == "check":
            result = plan(root, identity, args.workspace, writeback_copy)
        elif args.command == "activate":
            result = activate(root, identity, args.workspace, args.sha256, args.preview_only, writeback_copy)
        elif args.command == "wait":
            result = wait_for_job(root, identity, args.run_id, args.after)
        else:
            # Activation must not change the selected mode between reading it and dispatching a job.
            dispatch = args.command in {"start", "answer", "confirm-preview", "preview-copy", "confirm-copy", "retry-copy",
                                        "repair-android", "resume-graph", "resume-coordinator", "continue-offline"}
            with install_lock(root, shared=True) if dispatch and root.exists() else nullcontext():
                result = bound_command(root, identity, args)
    except (OSError, ValueError, RuntimeError, KeyError, subprocess.SubprocessError, zipfile.BadZipFile) as exc:
        previous = installed(root) if args.command == "activate" else None
        error = f"本次未开启，保留先前版本 {previous['version']}。{exc}" if previous else str(exc)
        print(json.dumps({"error": error}, ensure_ascii=False))
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
