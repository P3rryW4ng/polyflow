"""Public job events. The worker is the only writer. Readers own their cursors."""
from datetime import datetime

from common import utc_now
from model_recovery import REASONS


ROLES = {"coordinator":"协调者", "developer":"开发者", "tester":"测试者", "reviewer":"评审者"}
ACTIONS = {"coordinator":"分析需求与验收条件", "developer":"准备代码改动",
           "tester":"设计与核对测试", "reviewer":"核对变更与验收证据"}


def append(raw, kind, message, **fields):
    # Called inside the existing meter lock, before publishing the atomic status snapshot.
    events = raw.setdefault("events", [])
    events.append(dict(seq=len(events)+1, kind=kind, at=utc_now(),
                       round=len(raw.get("history", ()))+1, message=message, **fields))


def _action(raw, role):
    if raw.get("reason") == "android_entry":
        return {"coordinator":"核对待集成条件和跨模块调用方", "developer":"将已验收规则接入页面调用方",
                "tester":"设计入口测试与统一回归", "reviewer":"核对跨模块补丁、回归和离线验收边界"}[role]
    if raw.get("reason") == "android_batch":
        return {"coordinator":"区分离线规则与外部依赖", "developer":"开发可独立验证的规则",
                "tester":"设计独立测试与回归用例", "reviewer":"核对合并补丁、统一回归与未验收范围"}[role]
    if raw.get("reason") == "android_slice":
        return {"coordinator":"确认离线子任务边界", "developer":"开发离线子任务",
                "tester":"设计子任务独立测试", "reviewer":"核对子任务候选和实测证据"}[role]
    if raw.get("reason") == "discovery_resume":
        return {"coordinator":"按原验收条件定位模块", "developer":"准备首步草稿"}.get(role,ACTIONS[role])
    return ACTIONS[role]


def started(raw, row):
    role = row["role"]
    recovery = row.get("recovery")
    label = ROLES[role]
    model = row.get("model")
    task = row.get("task")
    if task is not None:
        label += f"（{task}）"
    info = dict(role=role, model=model, step=row.get("step"), task=task)
    if recovery:
        target = "备用模型" if recovery["fallback"] else "主模型"
        append(raw, "retry_started", f"{label}第 {recovery['attempt']}/{recovery['max_attempts']} 次调用，"
               f"使用{target} {model}。", attempt=recovery["attempt"], fallback=recovery["fallback"], **info)
    else:
        action = _action(raw, role)
        append(raw, "role_started", f"{label}开始{action}" + (f"（{model}）。" if model else "。"), **info)


def ended(raw, row):
    item = row.get("recovery")
    if not item:
        return
    phase = item["phase"]
    label = ROLES[row["role"]]
    if "task" in row:
        label += f"（{row['task']}）"
    info = dict(role=row["role"], model=item["model"], reason=item["reason"],
                attempt=item["attempt"], task=row.get("task"), step=row.get("step"))
    if phase == "waiting":
        target = "重试主模型" if item["model"] == item["next_model"] else "切换备用模型"
        append(raw, phase, f"{label}{REASONS[item['reason']]}，等待 {item['delay_seconds']} 秒后"
               f"{target} {item['next_model']}。", retry_at=item["retry_at"],
               next_model=item["next_model"], delay_seconds=item["delay_seconds"], **info)
    elif phase == "recovered":
        append(raw, phase, f"{label}已通过 {item['model']} 恢复，原工单继续。", **info)
    elif phase in ("stopped", "exhausted"):
        append(raw, "retry_stopped", f"{label}已停止重试，请查看工单状态。", stop=item["stop"], **info)


def _quote(reason):
    text = " ".join(reason.split()) if isinstance(reason, str) else ""
    if len(text) <= 180:
        return text
    end = text.rfind("。", 60, 180)
    return text[:end+1] if end >= 0 else text[:179]+"…"


def reviewed(raw, feedback):
    # Only the checked public review may supply a short quote. No model prompts or stderr.
    quote = _quote((feedback or {}).get("reason"))
    label = "评审退回，原工单自动返工。"
    append(raw, "review_returned", label + (f" 评审意见「{quote}」" if quote else ""), reason=quote)


def checks(raw, evidence):
    counts = {}
    for stage in ("baseline", "candidate"):
        run = evidence.get(stage) or {}
        keys = ("executed","failures","errors","skipped")
        if any(type(run.get(k)) is not int or run[k] < 0 for k in keys):
            return
        counts[stage] = {key:run[key] for key in keys}
    def describe(row):
        return f"执行 {row['executed']} 项，失败 {row['failures']}，错误 {row['errors']}，跳过 {row['skipped']}"
    append(raw, "checks", "原版"+describe(counts["baseline"])+"。候选"+describe(counts["candidate"])+"。", **counts)


def terminal(snapshot):
    """Generate a current verdict only AFTER the delivery gate, never from a model's text."""
    phase = snapshot["handoff"]["phase"]
    outcome = snapshot.get("result", {}).get("status")
    if phase in ("awaiting_writeback_confirmation", "confirmed_preview_passed") and snapshot.get("delivery"):
        return "completed", "开发完成，终审通过，待你验收。未写回。"
    if phase == "needs_revalidation":
        return "blocked", "当前版本须重新验收。"
    if phase == "written_back":
        return "written_back", "已写回，详见交付状态。"
    if phase == outcome == "entry_passed":
        return "ended", "跨模块入口离线回归与独立评审通过，未做设备验收，整单未验收，未写回。"
    if phase == outcome == "batch_passed":
        return "ended", "离线子任务统一回归和独立评审通过，整单未验收，未写回。"
    if phase == outcome == "native_draft_passed":
        return "ended", "局部原生 Gradle 单测和独立评审通过，整单仍待验收，未写回。"
    if phase == outcome == "slice_passed":
        return "ended", "离线子任务测试与独立评审通过，整单未验收，未写回。"
    if phase == outcome == "development_draft":
        return "ended", "原单模块定位完成，首步草稿未测试、未终审，未写回。"
    if outcome == "needs_clarification":
        return "clarification", "等待你的业务答复，按原问题继续。"
    report = snapshot.get("result", {})
    if outcome == "needs_changes" and (report.get("failure_kind") == "review_changes_requested"
                                      or report.get("review_passed") is False and report.get("evidence_passed") is True):
        reason = report.get("reason")
        quote = _quote(reason)
        return "review_returned", "评审退回，本轮已停止。" + (f" 评审意见「{quote}」" if quote else "")
    if phase == "impact_preview" and outcome == "impact_preview":
        return "preview", "影响预览已就绪。"
    if snapshot["state"] == "failed" or outcome in {"blocked", "needs_changes", "adapter_needed"}:
        return "blocked", "执行受阻，请查看工单状态。"
    return "ended", "本轮已结束，请查看交付状态。"


def duration(ms):
    return f"{ms//60000:02d}:{ms//1000%60:02d}"


def view(raw, snapshot):
    """Combine immutable past events with the live role clock. Never advance a reader."""
    if not raw or "events" not in raw:
        return None
    events = list(raw["events"])
    running = snapshot["state"] == "running"
    if not running:
        kind, message = terminal(snapshot)
        events.append(dict(seq=len(events)+1, kind=kind, message=message, at=raw.get("ended_at"),
                           round=len(raw.get("history", ()))+1))
    usage = snapshot["usage"]
    elapsed = usage.get("active_ms")
    header = []
    if elapsed is not None:
        header.append("已用 "+duration(elapsed))
    retries = sum(e["kind"] == "retry_started" for e in events)
    repairs = sum(e["kind"] == "review_returned" for e in raw["events"])
    if retries:
        header.append(f"模型重试 {retries} 次")
    if repairs:
        header.append(f"评审返工 {repairs} 轮")
    lines = [" · ".join(header)] if header else []
    latest = events[-1] if events else {}
    active = []
    if running:
        now = datetime.fromisoformat(utc_now())
        for row in raw["calls"]:
            if row["status"] != "running":
                continue
            role = row["role"]
            start = row.get("started_at")
            seconds = max(0,int((now-datetime.fromisoformat(start)).total_seconds())) if start else None
            model = row.get("model")
            reconnect = bool(row.get("reconnecting"))
            action = "模型连接中断，Codex 正在重连" if reconnect else _action(raw,role)
            label = ROLES[role] + (f"（{row['task']}）" if "task" in row else "")
            fields = [label, action]
            if model:
                fields.append(model)
            if seconds is not None:
                fields.append("本次 "+duration(seconds*1000))
            lines.append(" · ".join(fields))
            active.append(dict(role=role, model=model, seconds=seconds, action=action, reconnecting=reconnect, task=row.get("task")))
        waiting = any(x["phase"]=="waiting" for x in snapshot.get("model_recovery", ()))
        if not active and not waiting:
            lines.append("正在执行本地测试" if latest.get("kind") == "checking" else "正在处理工单材料或衔接下一步")
        role = active[0]["role"] if len(active)==1 else None
        if waiting:
            next_step = "等待到期后自动重试原步骤"
        elif any(item["reconnecting"] for item in active):
            next_step = "等待本次连接恢复或超时"
        elif role == "reviewer":
            next_step = "核对评审结果"
        elif role == "tester":
            next_step = "校验测试交付和执行条件"
        elif role == "developer":
            next_step = "校验代码改动"
        elif role == "coordinator":
            next_step = ("核对独立开发范围" if raw.get("reason") in {"android_slice", "android_batch", "android_entry"}
                         else "核对验收条件，必要时提问")
        else:
            next_step = "等待本轮结果"
        lines.append("下一步 · "+next_step+"，无需你操作。")
        current_round = len(raw.get("history", ())) + 1
        caller = next((e for e in reversed(events) if e["kind"] == "android_caller"
                       and e["round"] == current_round), None)
        if caller:
            lines.append(caller["message"])
        checked = next((e for e in reversed(events) if e["kind"] == "checks"
                        and e["round"] == current_round), None)
        if checked:
            lines.append("本轮实测 · " + checked["message"])
    elif latest.get("kind") == "review_returned":
        lines.append(latest["message"])
    elif latest.get("kind") == "completed":
        lines.append("下一步 · 查看实际改动与测试结果，再决定是否写回。")
    last_review = next((e for e in reversed(raw["events"]) if e["kind"]=="review_returned"), None)
    if last_review and last_review.get("reason"):
        lines.append("上次退回 · "+last_review["reason"])
    if retries and not snapshot.get("model_recovery"):
        recovered = next((e for e in reversed(events) if e["kind"]=="recovered"),None)
        if recovered:
            lines.append("此前恢复 · "+recovered["message"])
    return dict(events=events, cursor=len(events), active=active, elapsed_ms=elapsed,
                retries=retries, review_rounds=repairs, lines=lines)
