"""Measure dispatched role operations in the job worker's atomic status snapshots."""
from copy import deepcopy
from datetime import datetime, timedelta
from time import monotonic_ns
from threading import Lock

from common import ROLES, utc_now
import model_recovery
import job_progress


TOKEN_FIELDS = ("input_tokens", "output_tokens", "total_tokens", "cached_input_tokens",
                "cache_write_input_tokens", "reasoning_output_tokens")
UNAVAILABLE = {"availability": "unavailable", "elapsed_ms": None}


def outcome(record):
    value = record.get("result", {}).get("status")
    if value is None or value in {"passed","subtasks_passed","dual_subtasks_passed","needs_changes","needs_clarification","paused_before_development","blocked",
                                  "adapter_needed","not_reproduced","regression_failed","merge_conflict","subtask_dependency",
                                  "dependency_failed","resolution_failed","impact_preview","impact_unresolved","development_draft","native_draft_passed","slice_passed","batch_passed","entry_passed","needs_revalidation"}:
        return value
    return "other"


def problem(record, operations=()):
    """Publish only known diagnostic codes. Provider messages can contain private inputs."""
    if record["state"] == "failed":
        return {"kind": "worker_failed", "stage": "worker"}
    report = record.get("result", {})
    status = outcome(record)
    if status is None or status in {"passed", "subtasks_passed", "dual_subtasks_passed", "paused_before_development", "impact_preview", "development_draft", "native_draft_passed","slice_passed", "batch_passed", "entry_passed"}:
        return None
    kind = report.get("failure_kind")
    if kind not in {"build_or_runner_unavailable", "failing_test", "declared_tests_not_observed",
                    "regression_not_demonstrated", "review_changes_requested"}:
        if status == "needs_changes" and report.get("evidence_passed") is False:
            kind = "test_gate_failed"
        elif status == "needs_changes" and report.get("review_passed") is False:
            kind = "review_changes_requested"
        else:
            kind = status
    stage = report.get("failed_stage")
    if stage not in (*ROLES,"inspect","intake","standards","delivery","checks","checkpoint","discovery",
                     "gradle","patch","verify_version","setup","merge","regression","trace","history","impact"):
        stage = None
    if status == "blocked" and operations and operations[-1]["status"] == "contract_rejected":
        kind = operations[-1]["contract_validation"].get("issue","contract_rejected")
        stage = "coordinator"
    return {"kind":kind,"stage":stage}


def initial():
    return {"started_ns": monotonic_ns(), "created_at": utc_now(), "calls": [],
            "history": [], "reason": "initial", "events": []}


def _interval(start, end):
    """Only wait and wall time cross process or boot boundaries."""
    if not start or not end:
        return None
    try:
        delta = datetime.fromisoformat(end) - datetime.fromisoformat(start)
    except (TypeError, ValueError):
        return None
    return delta // timedelta(milliseconds=1) if delta.days >= 0 else None


def _waiting(record):
    return (record["state"] == "finished"
            and outcome(record) in {"needs_clarification", "paused_before_development", "needs_changes", "impact_preview"})


def _round(record, raw, elapsed, now):
    # Before per-run timers, resumed workers reused started_ns across pauses.
    mixed = "history" not in raw and (record.get("_answer") or record.get("_android_attempt", 1) > 1)
    wait = _interval(raw.get("ended_at"), now) if _waiting(record) else 0
    return {"reason": raw.get("reason", "legacy"), "end": len(raw["calls"]),
            "outcome": outcome(record) or record["state"], "elapsed_ms": elapsed,
            "active_ms": None if mixed else elapsed, "user_wait_ms": None if mixed else wait}


def continue_meter(current_record, reason, *, same_worker=False):
    """Seal one run and keep a single ordered list for legacy operation offsets."""
    if current_record["state"] == "running":
        raise ValueError("正在执行的工单不能重复启动。")
    raw = deepcopy(current_record.get("_meter") or {"calls": [], "missing_history": True})
    if "history" not in raw and current_record.get("_review_repair"):
        # 0.1.4 replaced the entire meter when resuming a review.
        raw["missing_history"] = True
    for call in raw["calls"]:
        if call["status"] == "running":
            call["status"] = "interrupted"
    # Reserve the rendered terminal cursor so that a resumed observer cannot miss a call.
    if not same_worker and "events" in raw:
        job_progress.append(raw, "continued", "上一轮已结束，原单继续。")
    previous = _round(current_record, raw, raw.pop("elapsed_ms", None), utc_now())
    raw.setdefault("history", []).append(previous)
    raw.pop("ended_at", None)
    raw.update(reason=reason, started_ns=monotonic_ns())
    return raw


def active_roles(record):
    """Return roles with an outstanding call in this execution snapshot."""
    if record["state"] != "running":
        return []
    meter = record.get("_meter")
    if not isinstance(meter, dict) or not isinstance(meter.get("calls"), list):
        return None
    active = {row["role"] for row in meter["calls"] if row["status"] == "running"}
    return [role for role in ROLES if role in active]


def _tokens(value):
    if not isinstance(value, dict):
        return None
    counts = {}
    for key in TOKEN_FIELDS:
        count = value.get(key)
        counts[key] = count if type(count) is int and count >= 0 else None
    if any(counts[k] is None for k in TOKEN_FIELDS[:3]):
        return None
    if value.get("complete") is False:
        counts["complete"] = False
    return counts


def _attach_contract(rows, trace, *, last_ref_error=False):
    """model_call_index is local to the step's Rooms.calls."""
    stages = trace.get("stages", ())
    for position, stage in enumerate(stages):
        index = stage.get("model_call_index")
        if (type(index) is not int or index < 0 or index >= len(rows) or rows[index]["role"] != "coordinator"
                or stage.get("status") not in {"accepted", "invalid"}
                or stage.get("name") not in {"contract","extract","check_conflicts","check_decisions"}):
            continue
        invalid = stage["status"] == "invalid"
        validation = {"stage":stage["name"], "status":stage["status"]}
        if invalid and (stage.get("issue") == "invalid_source_ref" or last_ref_error and position == len(stages)-1):
            validation["issue"] = "invalid_source_ref"
        rows[index]["contract_validation"] = validation


class JobMeter:
    """One worker owns the meter and its running status until final publication."""

    def __init__(self, raw, publish):
        self.raw = raw
        self.publish = publish
        self.step = None
        self._lock = Lock()

    def begin(self, role, rework, *, scope=None, recovery=None, model=None):
        with self._lock:
            row = {"role": role, "step": self.step, "rework": rework, "status": "running",
                   "started_ns": monotonic_ns(), "started_at": utc_now(), "elapsed_ms": None, "usage": None}
            if scope is not None:
                instance = f"{scope}:{role}"
                attempt = 1 + sum(call.get("instance") == instance for call in self.raw["calls"])
                row.update(task=scope, instance=instance, attempt=attempt)
            if recovery is not None:
                row.update(recovery=recovery, technical_retry=True, retry_wait_ms=recovery["wait_ms"])
            if model:
                row["model"] = model
            self.raw["calls"].append(row)
            job_progress.started(self.raw, row)
            self.publish()
            return row

    def reconnect(self, row):
        with self._lock:
            if row.get("reconnecting") or row["status"] != "running":
                return
            row["reconnecting"] = True
            label = job_progress.ROLES[row["role"]]
            job_progress.append(self.raw, "reconnecting", f"{label}的模型连接中断，Codex 正在重连，仍在原工单。",
                                role=row["role"], model=row.get("model"))
            self.publish()

    def testing(self, evidence=None):
        with self._lock:
            if evidence is None:
                job_progress.append(self.raw, "checking", "正在运行本地测试。")
            else:
                job_progress.checks(self.raw, evidence)
            self.publish()

    def android_caller(self, module, caller, library):
        with self._lock:
            job_progress.append(self.raw, "android_caller", f"正在核对调用方 {module} · {caller}，复用模块 {library}。")
            self.publish()

    def end(self, row, usage, status, *, recovery=None):
        with self._lock:
            if recovery is not None:
                row["recovery"] = recovery
            elif "recovery" in row and status == "succeeded":
                row["recovery"] = {**row["recovery"], "phase": "recovered"}
            if row.get("reconnecting") and status == "succeeded":
                job_progress.append(self.raw, "reconnected", f"{job_progress.ROLES[row['role']]}已恢复连接并返回结果。",
                                    role=row["role"], model=row.get("model"))
            job_progress.ended(self.raw, row)
            row.update(status=status, elapsed_ms=(monotonic_ns() - row["started_ns"]) // 1_000_000,
                       usage=_tokens(usage), ended_at=utc_now())
            self.publish()

    def record_contract(self, trace):
        with self._lock:
            history = self.raw.get("history")
            offset = trace.get("meter_offset", history[-1]["end"] if history else 0)
            rows = self.raw["calls"][offset:]
            if "meter_offset" not in trace:
                rows = [row for row in rows if row["step"] == self.step]
            _attach_contract(rows, trace)
            self.publish()

    def finish(self):
        self.raw["elapsed_ms"] = (monotonic_ns() - self.raw["started_ns"]) // 1_000_000
        self.raw["ended_at"] = utc_now()

    def next_round(self, reason, *, outcome='needs_changes', feedback=None):
        """Automatic transitions within the same worker have no user wait."""
        with self._lock:
            if (any(call["status"] == "running" for call in self.raw["calls"])
                    or any(event["phase"] == "waiting" for event in
                           model_recovery.progress({"state": "running", "_meter": self.raw}))):
                raise ValueError("岗位仍在执行，不能开始下一轮。")
            self.finish()
            record = {"state": "finished", "_meter": self.raw, "result": {"status": outcome}}
            updated = continue_meter(record, reason, same_worker=True)
            if reason == "review_rework":
                job_progress.reviewed(updated, feedback)
            elif reason == "checks_rework":
                job_progress.append(updated, "checks_returned", "测试未达到验收条件，原工单自动返工。")
            updated["history"][-1]["user_wait_ms"] = 0
            self.raw.clear()
            self.raw.update(updated)
            self.publish()


def _statistics(rows):
    known = [row["usage"] for row in rows if row["usage"] is not None]
    missing = len(rows) - sum(u.get("complete", True) for u in known)
    rework = [row for row in rows if row["rework"] and not row["technical_retry"]]
    rework_usage = [row["usage"] for row in rework if row["usage"] is not None]
    retries = [row for row in rows if row.get("technical_retry")]
    retry_usage = [row["usage"] for row in retries if row["usage"] is not None]
    problems = {}
    for row in rows:
        issue = row.get("contract_validation",{}).get("issue")
        for code in (None if row["technical_retry"] else row["rework"],
                     row["status"] if row["status"] not in {"succeeded", "running"} else None, issue):
            if code:
                problems[code] = problems.get(code, 0) + 1
    result = {"calls": len(rows), "failed_calls": sum(row["status"] not in {"succeeded", "running"} for row in rows),
              "call_errors": sum(row["call_status"] not in {"succeeded", "running"} for row in rows),
              "validation_rejections": problems.get("contract_rejected",0),
              "pending_calls": sum(row["status"] == "running" for row in rows),
              "elapsed_ms": (sum(row["elapsed_ms"] for row in rows) if all(row["elapsed_ms"] is not None for row in rows) else None),
              "missing_usage_calls": missing, "known_tokens": sum(u["total_tokens"] for u in known),
              "technical_retry_calls": len(retries),
              "retry_wait_ms": sum(r.get("retry_wait_ms", 0) for r in retries),
              "technical_retry_known_tokens": sum(u["total_tokens"] for u in retry_usage),
              "technical_retry_tokens": (sum(u["total_tokens"] for u in retry_usage)
                                         if len(retries) == sum(u.get("complete", True) for u in retry_usage) else None),
              "technical_retry_elapsed_ms": _sum_complete([row["elapsed_ms"] for row in retries]),
              "rework_calls": len(rework), "rework_known_tokens": sum(u["total_tokens"] for u in rework_usage),
              "rework_tokens": (sum(u["total_tokens"] for u in rework_usage)
                                if len(rework) == sum(u.get("complete", True) for u in rework_usage) else None),
              "rework_elapsed_ms": (sum(row["elapsed_ms"] for row in rework)
                                    if all(row["elapsed_ms"] is not None for row in rework) else None),
              "issues": problems}
    for key in TOKEN_FIELDS:
        result[key] = sum(u[key] for u in known) if not missing and all(u[key] is not None for u in known) else None
    return result


def _sum_complete(values):
    return None if None in values else sum(values)


def _counts(rows, missing_history=False):
    total = _statistics(rows)
    roles = {role: _statistics([row for row in rows if row["role"] == role]) for role in ROLES}
    if missing_history:
        for stats in (total, *roles.values()):
            for key in (*TOKEN_FIELDS, "rework_tokens", "technical_retry_tokens", "elapsed_ms",
                        "rework_elapsed_ms", "technical_retry_elapsed_ms"):
                stats[key] = None
    return {"total": total, "roles": roles}


def summary(record, *, details=False):
    raw = record.get("_meter")
    if raw is None:
        return dict(UNAVAILABLE)
    running = record["state"] == "running"
    now = monotonic_ns()
    elapsed = raw.get("elapsed_ms")
    if running:
        elapsed = max(0, (now - raw["started_ns"]) // 1_000_000)
    rows = []
    for call in raw["calls"]:
        row = {k: call[k] for k in ("role", "step", "rework", "status", "elapsed_ms", "usage")}
        row.update({k: call[k] for k in ("task", "instance", "attempt", "started_at", "ended_at",
                                       "technical_retry", "retry_wait_ms") if k in call})
        if "recovery" in call:
            event = call["recovery"]
            row.update(model=event["model"], fallback=event["fallback"], model_attempt=event["attempt"],
                       retry_reason=event["reason"])
        if "contract_validation" in call:
            row["contract_validation"] = call["contract_validation"]
        if row["status"] == "running":
            if running:
                row["elapsed_ms"] = max(0, (now - call["started_ns"]) // 1_000_000)
            else:
                row["status"] = "interrupted"
        row["call_status"] = row["status"]
        rows.append(row)
    # Older metered patch jobs have the validator's trace in the terminal report only.
    # Only the last rejected attempt can be attributed to its terminal diagnostic.
    report = record.get("result", {})
    if "coordinator_run" in report:
        _attach_contract(rows[report["coordinator_run"].get("meter_offset", 0):], report["coordinator_run"],
                         last_ref_error=report.get("failed_stage") == "coordinator"
                         and report.get("reason") == "规格引用了不存在的原文片段。")
    for row in rows:
        if row.get("contract_validation",{}).get("status") == "invalid" and row["call_status"] == "succeeded":
            row["status"] = "contract_rejected"
    timestamp = utc_now() if running or _waiting(record) else raw.get("ended_at")
    current = _round(record, raw, elapsed, timestamp)
    rounds = []
    offset = 0
    missing_history = raw.get("missing_history") or ("history" not in raw and "_review_repair" in record)
    for index, part in enumerate([*raw.get("history", ()), current], 1):
        calls = rows[offset:part["end"]]
        offset = part["end"]
        for row in calls:
            row["round"] = index
            row["technical_retry"] = row.get("technical_retry", False) or part["reason"] == "technical_retry"
        rounds.append({"round": index, "reason": part["reason"], "outcome": part["outcome"],
                       "active_ms": part["active_ms"],
                       "elapsed_ms": part["elapsed_ms"], "user_wait_ms": part["user_wait_ms"],
                       **_counts(calls, missing_history and index == 1 and not calls)})
    active = [part["active_ms"] for part in rounds]
    waiting = [part["user_wait_ms"] for part in rounds]
    elapsed = None if missing_history else _sum_complete([part["elapsed_ms"] for part in rounds])
    result = {"availability": "partial" if missing_history else "recorded", "elapsed_ms": elapsed,
              "active_ms": None if missing_history else _sum_complete(active),
              "known_active_ms": sum(ms for ms in active if ms is not None),
              "user_wait_ms": None if missing_history else _sum_complete(waiting),
              "current_wait_ms": current["user_wait_ms"], "wall_ms": _interval(raw.get("created_at"), timestamp),
              "rounds": rounds, "current_round": len(rounds), **_counts(rows, missing_history)}
    if details:
        result["operations"] = rows
    return result
