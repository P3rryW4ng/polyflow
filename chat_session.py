"""Store console routing state under the chat identity attached by the host."""
from contextlib import contextmanager
import fcntl
import os
from uuid import UUID

from archive_job import _json
from common import save, utc_now


COMMANDS = ("chat_on", "chat_off", "chat_status")
ROLES = {"coordinator": "协调者", "developer": "开发者", "tester": "测试者", "reviewer": "评审者"}


def chat_id(value):
    if not isinstance(value, str) or not value:
        raise ValueError("当前 MCP 请求缺少宿主聊天身份。")
    try:
        if str(UUID(value)) == value:
            return value
    except ValueError:
        pass
    raise ValueError("宿主聊天身份无效。")


def request_uuid(value):
    """Accept either case of the hyphenated request UUID without changing host identity rules."""
    if isinstance(value, str):
        try:
            normalized = str(UUID(value))
            if normalized == value.lower():
                return normalized
        except ValueError:
            pass
    raise ValueError("请求 UUID 无效。")


@contextmanager
def locked(state, identity, *, read_only=False):
    identity = chat_id(identity)
    folder = state / "chats"
    if folder.resolve() != folder:
        raise ValueError("聊天状态目录含有符号链接。")
    path = folder / (identity + ".json")
    empty = {"enabled": False, "run_id": None, "changed_at": None}
    if not read_only:
        folder.mkdir(mode=0o700, exist_ok=True)
    flags = os.O_RDONLY if read_only else os.O_CREAT | os.O_RDWR
    try:
        fd = os.open(folder / (identity + ".lock"), flags | os.O_NOFOLLOW, 0o600)
    except FileNotFoundError:
        if not read_only:
            raise
        yield path, empty
        return
    with os.fdopen(fd, "rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_SH if read_only else fcntl.LOCK_EX)
        record = _json(path) if os.path.lexists(path) else empty
        yield path, record


def control(command, state, identity, status):
    with locked(state, identity, read_only=command == "chat_status") as (path, record):
        changed = False
        if command != "chat_status":
            enabled = command == "chat_on"
            if record["enabled"] != enabled:
                record.update(enabled=enabled, changed_at=utc_now())
                save(path, record)
                changed = True
        bound = record["run_id"]
        snapshot = status(bound) if bound and command != "chat_on" else None
        result = {**record, "changed": changed}
        label = "已开启" if record["enabled"] else "已关闭"
        if command == "chat_on":
            result["connection"] = "available"
        if snapshot is not None:
            result["job_state"] = snapshot["state"]
        if command == "chat_off" and snapshot and snapshot["state"] == "running":
            label += "，原工单继续运行"
        lines = [f"当前聊天：{label}", f"绑定工单：{bound or '未绑定'}"]
        if command == "chat_status":
            roles = [] if snapshot is None else snapshot.get("active_roles")
            if snapshot is not None:
                result["handoff"] = snapshot["handoff"]
                lines.append(snapshot["handoff"]["reply"])
            result["active_roles"] = roles
            active = "未知" if roles is None else "、".join(ROLES[role] for role in roles) or "无"
            lines.append(f"当前在岗：{active}")
        return {**result, "reply": "\n".join(lines)}


def dispatch_job(state, identity, turn_id, arguments, start):
    with locked(state, identity) as (path, record):
        if not record["enabled"]:
            raise ValueError("当前聊天已关闭，请先发送 $polyflow on。")
        if arguments.get("request_id") is None and turn_id is not None:
            arguments = {**arguments, "request_id": f"codex:{identity}:{chat_id(turn_id)}"}
        result = start(**arguments)
        run_id = result["run_id"]
        if record["run_id"] != run_id:
            save(path, {**record, "run_id": run_id})
        return result
