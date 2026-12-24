"""Transitions of one persisted job. Callers serialize changes under the job lock."""
from common import canonical, sha, utc_now
import job_usage


def request_digest(request):
    return sha(canonical(request))


def check_request(record, request):
    """Historical jobs predate the fingerprint. Never mint a new one on read."""
    if "_request_sha256" in record and request_digest(request) != record["_request_sha256"]:
        raise ValueError("工单原始需求或派单配置已改变，不能沿用旧验收。")


def review_attempt(record):
    checkpoint = record.get("_review_repair")
    return checkpoint.get("attempt", 2) if checkpoint else 1


# Each continuation retains the earlier pins, but only the newest owns the live status.
OFFLINE_STAGES = ("_android_slice", "_android_batch", "_android_entry")
_OFFLINE_DIRS = {"_android_slice":"android-slices", "_android_batch":"android-batches",
                 "_android_entry":"android-entries"}


def offline_stage(record):
    return next((stage for stage in reversed(OFFLINE_STAGES) if stage in record), None)


def artifacts(job, record, version=1):
    """Resolve the current delivery from persisted identity, never a caller's path."""
    if type(version) is not int or version < 1:
        raise ValueError("工单版本无效。")
    if version > 1:
        out = job / f"revision-v{version}" / "artifacts"
    elif stage := offline_stage(record):
        import re
        frozen = record[stage]
        if not isinstance(frozen, dict) or not isinstance(frozen.get("pin_id"), str):
            raise ValueError("Android 子任务检查点无效。")
        key, number = frozen["pin_id"], frozen.get("attempt")
        if not re.fullmatch("[0-9a-f]{64}", key) or type(number) is not int or number < 1:
            raise ValueError("Android 子任务检查点或轮次无效。")
        root = job / _OFFLINE_DIRS[stage] / key
        # The original slice format placed attempt 1 directly under its pin.
        out = (root if stage == "_android_slice" and number == 1 else root/f"attempt-{number}")/"artifacts"
    elif record.get("_discovery"):
        import re
        frozen = record["_discovery"]
        key, number = frozen["checkpoint_id"], frozen["attempt"]
        if not re.fullmatch("[0-9a-f]{64}", key) or type(number) is not int or number < 1:
            raise ValueError("发现检查点或轮次无效。")
        out = job/"android-discovery"/key/f"attempt-{number}"
    elif record.get("_copy_repair"):
        out = job / "confirmed" / "repair" / "artifacts"
    elif record.get("_confirmed_preview"):
        out = job / "confirmed" / "artifacts"
    elif record.get("_review_repair"):
        from android_review_repair import artifact_dir
        if review_attempt(record) < 2:
            raise ValueError("续修轮号无效。")
        out = artifact_dir(job, record)
    else:
        out = job / "artifacts"
    if out.resolve() != out.absolute():
        raise ValueError("交付目录不能通过链接跳转。")
    return out


def review_action(record):
    if offline_stage(record):
        return None
    report = record.get("result", {})
    if record.get("_review_repair") and (
        record["state"] == "failed" or report.get("status") == "blocked"
    ):
        return "technical_retry"
    if (record["state"] == "finished" and report.get("status") == "needs_changes"
            and report.get("profile") == "android"
            and report.get("failure_kind") == "review_changes_requested"):
        return "review_rework"
    return None


def next_review_action(record, expected_attempt):
    """A replay is identified by the attempt the user saw, never by the latest reply."""
    if type(expected_attempt) is not int or expected_attempt < 1:
        raise ValueError("expected_attempt 必须是正整数。")
    current = review_attempt(record)
    if expected_attempt > current:
        raise ValueError("所选轮次尚未执行。")
    if expected_attempt < current or record["state"] == "running":
        return None
    action = review_action(record)
    if action:
        return action
    if record.get("_review_repair") and record.get("result", {}).get("status") == "passed":
        return None
    raise ValueError("工单当前没有可继续的普通 Android 终审退回。")


def continue_job(previous, reason, **checkpoint):
    """Preserve the decision history while dropping any previous approval."""
    record = {"state": "running", "run_id": previous["run_id"],
              "_meter": job_usage.continue_meter(previous, reason)}
    for key in ("_answer", "_previous_answers", "_request_sha256", "_coordinator_attempt", "_coordinator_history"):
        if key in previous:
            record[key] = previous[key]
    return {**record, **checkpoint}


def repair_checkpoint(previous, frozen):
    prior = previous.get("_review_repair", {})
    history = list(prior.get("history", []))
    if prior:
        history.append({k: v for k, v in prior.items() if k != "history"})
    return {**frozen, "history": history, "started_at": utc_now(),
            "attempt": review_attempt(previous) + 1}


def progress(snapshot):
    """Expose worker progress separately from the business outcome."""
    report = snapshot.get("result", {})
    phase = snapshot["state"]
    if phase == "running":
        active = snapshot.get("active_roles") or []
        phase = "executing" if active else "preparing_or_checking"
        if not active and any(item["phase"] == "waiting" for item in snapshot.get("model_recovery", ())):
            phase = "waiting_for_model"
    elif phase == "finished":
        phase = report.get("status", "finished")
        checked = snapshot.get("handoff", {}).get("phase")
        if checked in ("needs_revalidation", "impact_unresolved", "confirmed_preview_passed", "copy_regression_failed"):
            phase = checked
        elif phase == "passed" and snapshot.get("delivery"):
            phase = "applied" if snapshot.get("writeback") == "applied" else "awaiting_writeback"
    return {"phase": phase, "active_roles": snapshot.get("active_roles"),
            "round": snapshot.get("usage", {}).get("current_round"),
            "failed_stage": report.get("failed_stage")}
