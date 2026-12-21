"""Bounded transport recovery within one isolated role invocation."""
from datetime import datetime, timedelta
import math
import secrets
import time

from common import utc_now, WorkflowError
from provider_common import ModelCallError


REASONS = {"timeout": "响应超时", "server_overloaded": "服务器繁忙",
           "stream_disconnected": "断流后重连未成功"}
MAX_WAIT_SECONDS = 600  # Cumulative scheduled wait per invocation, excluding inference.
DEFAULT_DELAYS = (5, 10)


def valid_fallback(spec):
    backup = spec.get("fallback_model")
    if backup is None:
        return True
    from providers import MODEL_ID
    return (spec["backend"] == "codex" and isinstance(backup, str)
            and MODEL_ID.fullmatch(backup) is not None and spec["model"] != backup)


class Recovery:
    """Retry one failed call, never replay a task or a completed contract stage."""

    def __init__(self, spec):
        self.backend = spec["backend"]
        self.model = spec["model"]
        backup = spec.get("fallback_model")
        if not valid_fallback(spec):
            raise WorkflowError("备用模型须为同一 Codex 后端中不同于主模型的具体模型。")
        self.models = (self.model, self.model) + ((backup,) if backup else ())
        self.number = 1
        self.spent = 0
        self.current = None

    def failed(self, exc):
        if (self.backend != "codex" or not isinstance(exc, ModelCallError)
                or exc.kind not in REASONS):
            # Never retry invalid deliveries, auth, permissions, or unknown errors.
            return {**self.current, "phase": "stopped", "stop": "non_retryable"} if self.current else None
        event = dict(group=self.current["group"] if self.current else secrets.token_hex(12),
                     reason=exc.kind, model=self.model, fallback=self.number == 3,
                     attempt=self.number, max_attempts=len(self.models))
        if self.number == len(self.models):
            return dict(event, phase="exhausted", stop="attempt_limit")
        delay = exc.retry_after_seconds
        if delay is None:
            delay = DEFAULT_DELAYS[self.number-1]
        if type(delay) is not int or delay < 0 or max(1, delay) + self.spent > MAX_WAIT_SECONDS:
            # Never shorten an explicit server interval or evade it by changing models.
            return dict(event, phase="stopped", stop="wait_limit")
        delay = max(1, delay)
        self.spent += delay
        due = datetime.fromisoformat(utc_now()) + timedelta(seconds=delay)
        return dict(event, phase="waiting", next_model=self.models[self.number],
                    delay_seconds=delay, retry_at=due.isoformat())

    def wait(self, event):
        # JobMeter has already published the failure and released its lock.
        start = time.monotonic_ns()
        time.sleep(event["delay_seconds"])
        self.number += 1
        self.model = event["next_model"]
        self.current = dict(group=event["group"], phase="retrying", reason=event["reason"],
                            model=self.model, fallback=self.number == 3, attempt=self.number,
                            max_attempts=len(self.models),
                            wait_ms=(time.monotonic_ns() - start) // 1_000_000)


def progress(record):
    """Take the latest observation per call chain, even with concurrent role calls."""
    meter = record.get("_meter") or {}
    history = meter.get("history") or []
    offset = history[-1]["end"] if history else 0
    latest = {}
    for row in meter.get("calls", ())[offset:]:
        event = row.get("recovery")
        if not event:
            continue
        info = {k:v for k,v in event.items() if k != "group"}
        info["role"] = row["role"]
        for field in ("step", "task"):
            if row.get(field) is not None:
                info[field] = row[field]
        latest[event["group"]] = info
    for item in latest.values():
        if item["phase"] in ("waiting", "retrying") and record["state"] != "running":
            item.update(phase="stopped", stop="interrupted")
            for key in ("retry_at", "next_model", "delay_seconds"):
                item.pop(key, None)
        if item["phase"] == "waiting":
            remaining = datetime.fromisoformat(item["retry_at"]) - datetime.fromisoformat(utc_now())
            item["remaining_seconds"] = max(0, math.ceil(remaining.total_seconds()))
    return list(latest.values())


def lines(events, roles):
    for item in events:
        role = roles[item["role"]]
        if "task" in item:
            role += f"（{item['task']}）"
        phase = item["phase"]
        model = ("备用模型 " if item["fallback"] else "主模型 ") + item["model"]
        count = f"{item['attempt']}/{item['max_attempts']}"
        reason = REASONS[item["reason"]]
        if phase == "waiting":
            target = "重试主模型" if item["next_model"] == item["model"] else "切换备用模型"
            when = f"约 {item['remaining_seconds']} 秒后" if item["remaining_seconds"] else "即将"
            yield f"{role}第 {count} 次调用（{item['model']}）{reason}，等待重试。{when}{target} {item['next_model']}。"
        elif phase == "retrying":
            yield f"{role}因{reason}正在重试，第 {count} 次调用，使用{model}。"
        elif phase == "recovered":
            yield f"{role}已恢复，第 {count} 次调用成功，使用{model}。"
        elif phase == "exhausted":
            yield f"{role}第 {count} 次调用仍{reason}，已用完本次重试次数。"
        else:
            why = {"wait_limit": "服务端等待要求超出预算或无效",
                   "interrupted": "执行进程中断", "non_retryable": "收到不可重试的错误"}
            yield f"{role}第 {count} 次调用已停止重试，{why[item['stop']]}。"
