"""Carry only the verified production and test files of an approved offline batch."""
from subprocess import TimeoutExpired

import android_batch
from android_discovery_checkpoint import load_frozen
from android_scope import require
from archive_job import _json
from common import WorkflowError, canonical, sha
from lifecycle import artifacts, request_digest


def _collect(job, request, previous):
    report = previous["result"]
    require(previous["state"] == "finished" and previous["run_id"] == job.name
            and "_android_entry" not in previous and report["status"] == "batch_passed"
            and previous["_request_sha256"] == request_digest(request)
            and request == _json(job/"request.json"), "需从同一原单通过独立终审的离线批次继续。")
    batch = previous["_android_batch"]
    out = artifacts(job, {"_android_batch": batch})
    prior = _json(out.parents[1]/"prior-status.json")
    require(all(previous.get(k) == prior.get(k) for k in (
        "_discovery", "_android_slice", "_previous_answers", "_answer", "_request_sha256"
    )) and _json(out/"report.json") == report, "批次与原单项的材料或澄清记录不一致。")

    # The worker may have made several attempts. Earlier history must survive;
    # only the last attempt's ledger entries belong to the approved batch.
    meter, old = previous["_meter"], prior["_meter"]
    calls = _json(out/"calls.json")
    start = meter["history"][-1]["end"]
    require(type(start) is int and len(old["calls"]) <= start < len(meter["calls"])
            and meter["calls"][:len(old["calls"])] == old["calls"]
            and meter["history"][:len(old["history"])] == old["history"]
            and meter["reason"] == "android_batch", "作为接入依据的岗位调用记录不完整。")
    android_batch._independent(calls, meter["calls"][start:], report["tasks"])
    frozen, plan, items, evidence = android_batch._verify(out, request, batch, report)
    discovery = load_frozen(job, request, previous["_discovery"])
    require(all(frozen[k] == discovery[k] for k in ("contract", "standards", "clarifications")),
            "离线批次和原始发现材料不一致。")

    # _verify checks the cumulative production snapshot and each selected test
    # against the same patch and approval. Never carry the negative controls.
    sources = items[-1]["sources"]
    tests = dict(frozen["tests"])
    for item in items:
        tests.update(item["files"])
    regression = evidence["regression"]
    require(sha(canonical(sources)) == regression["sources_sha256"]
            and sha(canonical(tests)) == regression["tests_sha256"],
            "接入前生产源码或测试不属于已批准的统一回归。")
    count = sum(row["category"] == "integration" for row in plan["coverage"])
    require(count, "原批次未留下待集成的验收条件。")
    key = sha(canonical(["android-entry", job.name, previous, calls]))
    pin = dict(pin_id=key, base_commit=batch["base_commit"], module=batch["module"],
               acceptance_count=batch["acceptance_count"], clarification_count=batch["clarification_count"],
               prior_change_id=report["change_id"], prior_evidence_id=report["evidence_id"],
               integration_count=count)
    return pin, dict(frozen, sources=sources, tests=tests, prior_plan=plan, prior_report=report,
                     prior_cases=regression["cases"], prior_focus=frozen["prior_plan"]["id"],
                     model=discovery["model"])


def _read(job, request, *, previous=None, pin=None):
    try:
        if pin is not None:
            root = artifacts(job, {"_android_entry": dict(pin, attempt=1)}).parents[1]
            previous = _json(root/"prior-status.json")
        checked, documents = _collect(job, request, previous)
        if pin is not None:
            require(all(pin[k] == v for k, v in checked.items()), "原批次与跨模块接入预览不一致。")
        return checked, documents
    except WorkflowError:
        raise
    except (TypeError, KeyError, IndexError, AttributeError, ValueError, OSError, TimeoutExpired):
        raise WorkflowError("原批次接入材料缺失、损坏或已经改变。") from None


def freeze(job, request, previous):
    """Preview a completed batch without reading or changing live job status."""
    return _read(job, request, previous=previous)[0]


def load(job, request, pin):
    """Recover the approved inputs from the locked job's original batch snapshot."""
    return _read(job, request, pin=pin)[1]
