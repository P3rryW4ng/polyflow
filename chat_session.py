"""Store console routing state under the chat identity attached by the host."""
from contextlib import contextmanager
import fcntl
import os
import re
from uuid import UUID

from archive_job import _json
from common import save, utc_now
from job_progress import ROLES


COMMANDS = ("chat_on", "chat_off", "chat_status")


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


def control(command, state, identity, status, *, allow_preview_confirmation=False):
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
                handoff = result["handoff"] = snapshot["handoff"]
                # The Skill's version identifies the installed runtime, not the current patch.
                if "version" in snapshot:
                    result["job_version"] = snapshot["version"]
                for field in ("workflow", "automatic", "copy_regression", "copy_repair", "copy_diagnosis",
                              "model_recovery", "android_offline", "coordinator_attempt", "can_resume_coordinator"):
                    if field in snapshot:
                        result[field] = snapshot[field]
                if "progress" in snapshot:
                    result["progress"] = snapshot["progress"]
                    lines.extend(snapshot["progress"]["lines"])
                lines.append(handoff["reply"])
                if "impact_confirmation" in snapshot:
                    result["impact_confirmation"] = snapshot["impact_confirmation"]
                elif (allow_preview_confirmation and snapshot.get("workflow") == "impact-preview"
                      and handoff.get("can_confirm_preview") is True):
                    lines.append(f"预览标识：{handoff['preview_id']}")
                    if record["enabled"]:
                        lines.append("如需在本单继续开发，请回复「确认按这份预览继续开发」。本次确认不授权写回。")
                if "graph_attempt" in snapshot:
                    result.update({key:snapshot[key] for key in ("graph_concurrency","graph_attempt","can_resume_graph")})
                    lines.append(f"依赖图执行轮号：{snapshot['graph_attempt']}，并发上限：{snapshot['graph_concurrency']}")
                    if snapshot["can_resume_graph"]:
                        lines.append("如需继续本单，请回复「重试依赖图」。")
                pending = snapshot.get("result", {})
                if (snapshot["state"] == "finished" and pending.get("status") == "needs_clarification"
                        and pending.get("question_id") and pending.get("questions")):
                    result["pending_question"] = {key:pending[key] for key in ("question_id","questions")}
                    lines.extend(pending["questions"])
                rework = snapshot.get("android_review_repair")
                if rework:
                    result["android_review_repair"] = rework
                    lines.extend((f"返工轮数：{rework['attempts']}",f"首轮退回：{rework['first']['reason']}"))
                    current = rework["current"]
                    subject = snapshot["handoff"].get("acceptance_subject", {})
                    if current.get("change_id") and current["change_id"] != subject.get("candidate_id"):
                        lines.append("返工候选："+current["change_id"])
                    if current.get("evidence_id") and current["evidence_id"] != subject.get("evidence_id"):
                        lines.append("返工测试证据："+current["evidence_id"])
                    if current.get("changed_sources"):
                        lines.append("返工改动："+ "、".join(current["changed_sources"]))
                    if current.get("development"):
                        lines.append("开发者自述："+current["development"])
                    if current.get("review_reason"):
                        lines.append("终审意见："+current["review_reason"])
                    elif current.get("reason"):
                        lines.append("本轮结果："+current["reason"])
                expected = snapshot.get("next_review_attempt")
                if not rework and "next_review_attempt" not in snapshot and (
                        snapshot["state"] == "finished" and pending.get("status") == "needs_changes"
                        and pending.get("profile") == "android"
                        and pending.get("failure_kind") == "review_changes_requested"):
                    expected = 1  # Pre-v0.2 first review receipt
                if type(expected) is int and expected > 0:
                    result["can_repair_android_review"] = True
                    result["next_review_attempt"] = expected
                    if not rework and pending.get("reason"):
                        lines.append("终审退回："+pending["reason"])
                    if rework and snapshot["state"] == "failed":
                        lines.append("返工中断："+snapshot.get("error", "后台任务未完成。"))
                    lines.append(f"如需从第 {expected} 轮继续，请回复「按终审意见继续修复」。")
            result["active_roles"] = roles
            active = "未知" if roles is None else "、".join(ROLES[role] for role in roles) or "无"
            waiting = [ROLES[item["role"]] for item in result.get("model_recovery", ()) if item["phase"] == "waiting"]
            if waiting:
                active += "（等待重试：" + "、".join(dict.fromkeys(waiting)) + "）"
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


def answer_bound_job(state, identity, question_id, answer, consume):
    with locked(state, identity, read_only=True) as (_, record):
        if not record["run_id"]:
            raise ValueError("当前聊天没有绑定工单。")
        return consume(record["run_id"], question_id, answer)


def continue_offline_job(state, identity, run_id, consume, *, expected_attempt=None):
    if not isinstance(run_id, str) or request_uuid(run_id) != run_id:
        raise ValueError("请提供原工单的完整 UUID。")
    with locked(state, identity) as (path, record):
        if not record["enabled"]:
            raise ValueError("当前聊天已关闭，请先发送 $polyflow on。")
        if record["run_id"] not in (None, run_id):
            raise ValueError("当前聊天已绑定另一工单，请在原聊天或未绑定的聊天续办。")
        result = (consume(run_id) if expected_attempt is None
                  else consume(run_id, expected_attempt=expected_attempt))
        if result.get("run_id") != run_id:
            raise ValueError("续办回执的工单号不一致。")
        if record["run_id"] is None:
            save(path, {**record, "run_id":run_id})
        return result


def _consume_bound(state, identity, run_id, consume, *credentials):
    """Keep the chat enabled and bound to the displayed job throughout the operation."""
    with locked(state, identity, read_only=True) as (_, record):
        if record["enabled"] is not True:
            raise ValueError("当前聊天已关闭，请先发送 $polyflow on。")
        if not record["run_id"]:
            raise ValueError("当前聊天没有绑定工单。")
        if run_id != record["run_id"] or request_uuid(run_id) != run_id:
            raise ValueError("当前聊天绑定的工单与已展示的工单不一致，请重新查看。")
        return consume(run_id, *credentials)


def confirm_bound_preview(state, identity, run_id, preview_id, consume):
    if not isinstance(preview_id, str) or not re.fullmatch(r"[a-f0-9]{64}", preview_id):
        raise ValueError("确认须使用所展示预览的完整 preview_id。")
    return _consume_bound(state, identity, run_id, consume, preview_id)


def preview_bound_copy(state, identity, run_id, consume):
    return _consume_bound(state, identity, run_id, consume)


def _copy_approval(approval_id):
    if not isinstance(approval_id, str) or not re.fullmatch(r"[a-f0-9]{64}", approval_id):
        raise ValueError("请使用已展示的完整副本写回标识 approval_id。")


def confirm_bound_copy(state, identity, run_id, approval_id, consume):
    _copy_approval(approval_id)
    return _consume_bound(state, identity, run_id, consume, approval_id)


def retry_bound_copy(state, identity, run_id, approval_id, expected_attempt, consume):
    _copy_approval(approval_id)
    if type(expected_attempt) is not int or expected_attempt < 1:
        raise ValueError("继续副本回归须提供已展示的失败轮号，必须是正整数。")
    return _consume_bound(state, identity, run_id, consume, approval_id, expected_attempt)


def resume_bound_coordinator(state, identity, run_id, expected_attempt, consume):
    if type(expected_attempt) is not int or expected_attempt < 1:
        raise ValueError("重试协调者须提供已展示的轮号，必须是正整数。")
    return _consume_bound(state, identity, run_id, consume, expected_attempt)


def resume_bound_job(state, identity, consume, *, expected_attempt):
    if type(expected_attempt) is not int or expected_attempt < 1:
        raise ValueError("续办所依据的轮号必须是正整数。")
    with locked(state,identity,read_only=True) as (_,record):
        if not record["run_id"]:
            raise ValueError("当前聊天没有绑定工单。")
        return consume(record["run_id"], expected_attempt=expected_attempt)


def repair_bound_android_job(state, identity, consume, *, expected_attempt=1):
    return resume_bound_job(state, identity, consume, expected_attempt=expected_attempt)
