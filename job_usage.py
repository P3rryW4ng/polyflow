"""Measure dispatched role operations in the job worker's atomic status snapshots."""
from time import monotonic_ns
from threading import Lock

from common import ROLES, utc_now


TOKEN_FIELDS = ("input_tokens", "output_tokens", "total_tokens", "cached_input_tokens",
                "cache_write_input_tokens", "reasoning_output_tokens")
UNAVAILABLE = {"availability": "unavailable", "elapsed_ms": None}


def outcome(record):
    value = record.get("result", {}).get("status")
    if value is None or value in {"passed","subtasks_passed","dual_subtasks_passed","needs_changes","needs_clarification","paused_before_development","blocked",
                                  "adapter_needed","regression_failed","merge_conflict","subtask_dependency",
                                  "dependency_failed","resolution_failed"}:
        return value
    return "other"


def problem(record, operations=()):
    """Publish only known diagnostic codes. Provider messages can contain private inputs."""
    if record["state"] == "failed":
        return {"kind": "worker_failed", "stage": "worker"}
    report = record.get("result", {})
    status = outcome(record)
    if status is None or status in {"passed", "subtasks_passed", "dual_subtasks_passed", "paused_before_development"}:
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
                     "gradle","patch","verify_version","setup","merge","regression"):
        stage = None
    if status == "blocked" and operations and operations[-1]["status"] == "contract_rejected":
        kind = operations[-1]["contract_validation"].get("issue","contract_rejected")
        stage = "coordinator"
    return {"kind":kind,"stage":stage}


def initial():
    return {"started_ns": monotonic_ns(), "calls": []}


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
                or stage.get("name") not in {"contract","extract","check_conflicts"}):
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

    def begin(self, role, rework, *, scope=None):
        with self._lock:
            row = {"role": role, "step": self.step, "rework": rework, "status": "running",
                   "started_ns": monotonic_ns(), "started_at": utc_now(), "elapsed_ms": None, "usage": None}
            if scope is not None:
                instance = f"{scope}:{role}"
                attempt = 1 + sum(call.get("instance") == instance for call in self.raw["calls"])
                row.update(task=scope, instance=instance, attempt=attempt)
            self.raw["calls"].append(row)
            self.publish()
            return row

    def end(self, row, usage, status):
        with self._lock:
            row.update(status=status, elapsed_ms=(monotonic_ns() - row["started_ns"]) // 1_000_000,
                       usage=_tokens(usage), ended_at=utc_now())
            self.publish()

    def record_contract(self, trace):
        with self._lock:
            rows = self.raw["calls"][trace["meter_offset"]:] if "meter_offset" in trace else [
                row for row in self.raw["calls"] if row["step"] == self.step]
            _attach_contract(rows, trace)
            self.publish()

    def finish(self):
        self.raw["elapsed_ms"] = (monotonic_ns() - self.raw["started_ns"]) // 1_000_000


def _statistics(rows):
    known = [row["usage"] for row in rows if row["usage"] is not None]
    missing = len(rows) - sum(u.get("complete", True) for u in known)
    rework = [row for row in rows if row["rework"]]
    rework_usage = [row["usage"] for row in rework if row["usage"] is not None]
    problems = {}
    for row in rows:
        issue = row.get("contract_validation",{}).get("issue")
        for code in (row["rework"], row["status"] if row["status"] not in {"succeeded", "running"} else None, issue):
            if code:
                problems[code] = problems.get(code, 0) + 1
    result = {"calls": len(rows), "failed_calls": sum(row["status"] not in {"succeeded", "running"} for row in rows),
              "call_errors": sum(row["call_status"] not in {"succeeded", "running"} for row in rows),
              "validation_rejections": problems.get("contract_rejected",0),
              "pending_calls": sum(row["status"] == "running" for row in rows),
              "elapsed_ms": (sum(row["elapsed_ms"] for row in rows) if all(row["elapsed_ms"] is not None for row in rows) else None),
              "missing_usage_calls": missing, "known_tokens": sum(u["total_tokens"] for u in known),
              "rework_calls": len(rework), "rework_known_tokens": sum(u["total_tokens"] for u in rework_usage),
              "rework_tokens": (sum(u["total_tokens"] for u in rework_usage)
                                if len(rework) == sum(u.get("complete", True) for u in rework_usage) else None),
              "rework_elapsed_ms": (sum(row["elapsed_ms"] for row in rework)
                                    if all(row["elapsed_ms"] is not None for row in rework) else None),
              "issues": problems}
    for key in TOKEN_FIELDS:
        result[key] = sum(u[key] for u in known) if not missing and all(u[key] is not None for u in known) else None
    return result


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
        row.update({k: call[k] for k in ("task", "instance", "attempt", "started_at", "ended_at") if k in call})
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
    result = {"availability": "recorded", "elapsed_ms": elapsed, "total": _statistics(rows),
              "roles": {role: _statistics([row for row in rows if row["role"] == role]) for role in ROLES}}
    if details:
        result["operations"] = rows
    return result
