"""A bounded retry of the first Android contract. No approval or draft is replayed."""
import json
from pathlib import Path
import tempfile

from common import WorkflowError, base_of, canonical, sha
from coordinator_strategy import configured_strategy, contract_input
from lifecycle import check_request

FILES = ("report.json", "sources.json", "standards.json", "project.json", "public-symbols.json")


def eligible(request, record):
    """Pure status predicate. All mutable materials are checked again under lock."""
    if record.get("_coordinator_preflight_failed"):
        return record.get("state") == "failed" and bool(record.get("_coordinator_history"))
    report = record.get("result", {})
    trace = report.get("coordinator_run", {})
    stages = trace.get("stages", [])
    calls = report.get("model_calls", [])
    raw = record.get("_meter") or {}
    history = raw.get("history") or []
    meter = raw.get("calls", [])[history[-1]["end"] if history else 0:]
    last = meter[-1].get("recovery", {}) if meter else {}
    return bool(
        record.get("state") == "finished" and record.get("_request_sha256")
        and not {"android_maintenance", "subtasks", "subtask_concurrency", "graph_concurrency"}.intersection(request)
        and not {"_answer", "_previous_answers", "_discovery", "_review_repair", "_confirmed_preview",
                 "_copy_repair"}.intersection(record)
        and request.get("workflow", "feature") == "feature" and report.get("workflow") == "feature"
        and report.get("status") == "blocked" and report.get("profile") == "android"
        and report.get("workspace_type") == "git" and report.get("failed_stage") == "coordinator"
        and not report.get("clarifications") and not trace.get("contract_sha256")
        and configured_strategy(request["config"]) == trace.get("strategy") == "classic-v1"
        and len(stages) == 1 and stages[0].get("name") == "contract" and stages[0].get("status") == "failed"
        and calls and all(c.get("role") == "coordinator" and c.get("failure_kind") == "provider_error"
                          for c in calls)
        and len(meter) == len(calls) == last.get("attempt") == last.get("max_attempts")
        and len(meter) in (2, 3) and last.get("phase") == "exhausted" and last.get("reason") == "timeout"
        and calls[-1].get("failure_reason") == "timeout"
        and meter[-1].get("role") == "coordinator" and meter[-1].get("status") == "provider_error")


def _history(job, attempt):
    if type(attempt) is not int or attempt < 1:
        raise WorkflowError("协调者恢复轮号无效。")
    folder = job/"coordinator-history"/f"attempt-{attempt}"
    if folder.resolve() != folder:
        raise WorkflowError("协调者历史目录不可经过链接。")
    return folder


def _checked(job, request, record):
    from android_discovery_checkpoint import _check_baseline
    from archive_job import _data
    from role_notes import rooms_for_job
    from workflow import sources_for

    check_request(record, request)
    if not eligible(request, record) or record["run_id"] != job.name:
        raise WorkflowError("仅可续办普通 Android 原单首次验收分析超时且已耗尽重试的轮次。")
    folder = job/"artifacts"
    if folder.resolve() != folder or {p.name for p in folder.iterdir()} != set(FILES):
        raise WorkflowError("原单已有后续产物或缺少协调者输入，不能重试。")
    raw = {name: _data(folder/name) for name in FILES}
    data = {k: json.loads(v) for k, v in raw.items()}
    report, config = data["report.json"], request["config"]
    if report != record["result"] or base_of(Path(config["workspace"])) != report["base_commit"]:
        raise WorkflowError("原单报告或项目基线已变化。")
    _check_baseline(config, data, report["base_commit"])
    rooms_for_job(Path(config["workspace"]), config)
    docs = sources_for(config, request["title"], request["files"])
    payload = contract_input(docs, data["standards.json"], data["project.json"], data["public-symbols.json"])
    fingerprint = report["coordinator_run"]["stages"][0]["input_sha256"]
    if docs != data["sources.json"] or sha(canonical(payload)) != fingerprint:
        raise WorkflowError("原始需求、附件或协调者输入已改变，不能沿用本次恢复。")
    return raw


def prepare(job, request, current):
    history = current.get("_coordinator_history", [])
    if current.get("_coordinator_preflight_failed"):
        if not eligible(request, current):
            raise WorkflowError("协调者预检记录不完整。")
        # Reusing an untouched pin still requires a fresh confirmation number.
        verified_inputs(job, request, current)
        return history
    return [*history, freeze(job, request, current, len(history) + 1)]


def freeze(job, request, record, attempt):
    """Keep the failed report byte-for-byte before publishing a new running state."""
    from archive_job import _data
    raw = _checked(job, request, record)
    raw["status.json"] = _data(job/"status.json")
    if json.loads(raw["status.json"]) != record:
        raise WorkflowError("工单状态已改变。")
    folder = _history(job, attempt)
    folder.parent.mkdir(mode=0o700, exist_ok=True)
    if not folder.exists():
        with tempfile.TemporaryDirectory(dir=folder.parent) as temporary:
            for name, body in raw.items():
                (Path(temporary)/name).write_bytes(body)
            Path(temporary).rename(folder)
    if any(_data(folder/k) != v for k, v in raw.items()):
        raise WorkflowError("恢复历史与原始工单不一致。")
    return {k: sha(v) for k, v in raw.items()}


def verified_inputs(job, request, running):
    from archive_job import _data
    history = running["_coordinator_history"]
    folder = _history(job, len(history))
    previous = _data(folder/"status.json")
    record = json.loads(previous)
    raw = _checked(job, request, record)
    hashes = {k: sha(v) for k, v in raw.items()}
    if ({**hashes, "status.json": sha(previous)} != history[-1]
            or any(_data(folder/name) != body for name, body in raw.items())):
        raise WorkflowError("恢复执行前工单材料发生变化。")
    return {"source_docs": json.loads(raw["sources.json"]), "expected_base": record["result"]["base_commit"],
            "retry_input": record["result"]["coordinator_run"]["stages"][0]["input_sha256"]}


def history_files(job, status):
    """Only the six frozen files of each approved retry enter an archive preview."""
    from archive_job import _data
    history = status.get("_coordinator_history", [])
    attempt_count = status.get("_coordinator_attempt", 1)
    if len(history) > attempt_count - 1 or (attempt_count > 1 and not history):
        raise WorkflowError("协调者失败记录不完整。")
    for attempt, hashes in enumerate(history, 1):
        folder = _history(job, attempt)
        for name in (*FILES, "status.json"):
            path = folder/name
            if sha(_data(path)) != hashes.get(name):
                raise WorkflowError("协调者失败记录与工单登记不符。")
            yield path.relative_to(job)
