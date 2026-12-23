"""Carry a reviewed JVM slice into a batch without trusting mutable live status."""
from subprocess import TimeoutExpired

import android_slice as single
from android_scope import require
from archive_job import _json
from common import WorkflowError, canonical, sha
from lifecycle import artifacts, request_digest


def _collect(job, request, previous):
    report = previous["result"]
    require(previous["state"] == "finished" and previous["run_id"] == job.name
            and "_android_batch" not in previous and report["status"] == "slice_passed"
            and previous["_request_sha256"] == request_digest(request)
            and request == _json(job/"request.json"), "仅可从同一原工单已批准的离线子任务继续。")
    pin = previous["_android_slice"]
    # artifacts validates the path components before any material is opened.
    out = artifacts(job, {"_android_slice":pin})
    require(_json(out/"pin.json") == pin and _json(out/"report.json") == report,
            "原单项的检查点或批准回执已改变。")
    draft = _json(job/"android-slices"/pin["pin_id"]/"prior-status.json")
    require(previous["_discovery"] == draft["_discovery"]
            and previous.get("_answer") == draft.get("_answer")
            and previous.get("_previous_answers", []) == draft.get("_previous_answers", []),
            "原单项的发现检查点或澄清历史已改变。")
    old = draft["_meter"]["calls"]
    history = previous["_meter"]["calls"]
    calls = _json(out/"calls.json")
    require(len(history) >= len(old) + len(calls) and history[:len(old)] == old
            and calls[-1]["role"] == calls[-1]["receipt"]["role"] == history[-1]["role"] == "reviewer"
            and history[-1]["status"] == "succeeded",
            "原单项缺少独立终审或历史调用记录。")
    frozen = single._pinned(job, request, pin)
    single._verify_round(out, report, pin, frozen)
    directory = out/f"round-{report['iteration']}"
    plan = _json(out/"plan.json")
    scope = single._scope(frozen, pin, plan)
    sources = {**frozen["sources"], scope["production_path"]:_json(directory/"developer.json")["source"]}
    tests = {scope["test_path"]:_json(directory/"tester.json")["source"]}
    candidate = _json(directory/"candidate/result.json")
    # Recheck the exact buffers handed to the next stage, including the test inventory.
    evidence = _json(directory/"evidence.json")
    binding = _json(directory/"binding.json")
    require(single._digest(binding) == report["change_id"] and binding["scope"] == scope
            and binding["production_sha256"] == single._digest(sources)
            and binding["tests_sha256"] == single._digest(tests)
            and single._digest(evidence) == report["evidence_id"] and evidence["candidate"] == candidate,
            "原单项的生产文件、测试或用例回执与批准版本不一致。")
    key = sha(canonical(["android-batch",job.name,request_digest(request),previous,plan,calls]))
    checkpoint = dict(pin_id=key, base_commit=pin["base_commit"], module=pin["module"],
                      acceptance_count=pin["acceptance_count"], clarification_count=pin["clarification_count"],
                      prior_change_id=report["change_id"], prior_evidence_id=report["evidence_id"])
    return checkpoint, dict(frozen, sources=sources, tests=tests, prior_plan=plan,
                            prior_report=report, prior_cases=candidate["cases"])


def _read(job, request, *, previous=None, pin=None):
    try:
        if pin is not None:
            root = artifacts(job, {"_android_batch":dict(pin,attempt=1)}).parent.parent
            previous = _json(root/"prior-status.json")
        verified, documents = _collect(job, request, previous)
        if pin is not None:
            require(all(pin[k] == value for k,value in verified.items()), "原单项材料与批次预览不一致。")
        return verified, documents
    except WorkflowError:
        raise
    except (TypeError, KeyError, IndexError, AttributeError, ValueError, OSError, TimeoutExpired):
        raise WorkflowError("原单项材料缺失、格式无效或已发生变化。") from None


def freeze(job, request, previous):
    """Bind the original successful slice, even during a later batch retry."""
    return _read(job, request, previous=previous)[0]


def load(job, request, pin):
    """Return only approved production sources and tests, excluding the faulty control."""
    return _read(job, request, pin=pin)[1]
