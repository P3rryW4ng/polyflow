"""Read and pin an ordinary Android job stopped at Gradle module selection."""
import json
from pathlib import Path
from subprocess import TimeoutExpired

from archive_job import COMMIT, SHA256, _data
from common import HERE, WorkflowError, blobs, canonical, sha, text_files
from coordinator_strategy import _checked_contract
from decision_review import review_answers
from lifecycle import request_digest
from policy import load_policy
from project import inspect_project
from semantics import public_index


FILES = ("report.json", "project.json", "contract.json", "standards.json", "sources.json",
         "public-symbols.json", "android/report.json", "android/task.json", "android/gradle-model.json")


def _require(ok, message):
    if not ok:
        raise WorkflowError(message)


def _check_contract(job, request, records, answers):
    contract = records["contract.json"]
    docs = records["sources.json"]
    title = request["title"]
    history = records.get("clarifications.json", [])
    _require(len(docs) == bool(title.strip()) + len(request["files"]) + len(answers)
             and (not title.strip() or docs[0] == {"name":"主窗口", "sha256":sha(title.encode()),
                  "segments":[{"id":"chat", "text":title}], "warnings":[]}),
             "原单需求来源不一致。")
    _require([item["answer"] for item in history] == answers, "原单的澄清历史与答复不一致。")
    for index, item in enumerate(history):
        answer = item["answer"]
        questions = item["contract_before_answer"]["questions"]
        ref = f"answer-{index + 1}"
        text = answer["answer"]
        _require(questions and answer["questions"] == questions
                 and answer["question_id"] == sha(canonical([job.name, index, questions]))
                 and answer["source_ref"] == ref and text.strip()
                 and docs[index - len(history)] == {"name":f"用户答复 {index + 1}", "sha256":sha(text.encode()),
                     "segments":[{"id":ref, "text":text}], "warnings":[]},
                 "原单的澄清问题、答复或来源编号不一致。")

    refs = {a["source_ref"] for a in answers}
    _require(contract["questions"] == [] and _checked_contract(contract, docs, records["public-symbols.json"], refs) == contract
             and sha(canonical(contract)) == records["report.json"]["coordinator_run"]["contract_sha256"],
             "原单验收合同不完整或与原协调结果不一致。")
    if answers:
        # Replay the same structural checks over recorded decisions, without calling any model.
        def recorded_decisions(stage, materials, schema, validate):
            return validate({"decisions":contract["decisions"]})

        _require(review_answers(recorded_decisions, docs, answers, contract) == contract["decisions"],
                 "原单答复与验收条件不一致。")


def _check_baseline(config, records, base):
    repo = Path(config["workspace"]).expanduser().resolve(strict=True)
    _require(COMMIT.fullmatch(base) and records["report.json"]["workspace_id"] == sha(str(repo).encode()),
             "原单与仓库或基线不匹配。")
    # Read immutable objects at the original commit. Never inspect, switch or reset the live checkout.
    try:
        plan = inspect_project(repo, base)
    except ValueError:
        raise WorkflowError("原单的 Git 基线已不可读取。") from None
    _require(plan["base_commit"] == base and plan["profile"] == "android" and plan == records["project.json"]
             and public_index(repo, base, plan) == records["public-symbols.json"],
             "项目或公开符号与原单基线不一致。")
    rules = [p for p in plan["public_files"] if Path(p).name in {"AGENTS.md","QUALITY.md","CONTRIBUTING.md","STANDARDS.md"}]
    files = blobs(repo, base, rules)
    standard = Path(config.get("standards", HERE/"standards.md"))
    _require(records["standards.json"] == {"user":standard.read_text(encoding="utf-8"),
             "project":text_files(files, files), "machine_rules":load_policy(config)},
             "原单的标准或保护规则已改变。")


def _collect(job, request, previous, checkpoint=None):
    _require(not any(k in request for k in ("android_maintenance", "subtasks", "subtask_concurrency", "graph_concurrency"))
             and not any(k in previous for k in ("_discovery", "_review_repair", "_copy_repair", "_confirmed_preview"))
             and request.get("workflow", "feature") == "feature", "仅支持普通 Android 模块发现续办。")
    fingerprint = request_digest(request)
    _require(request_digest(json.loads(_data(job/"request.json"))) == fingerprint,
             "原单请求或项目配置已改变。")
    out = job/"artifacts"
    raw = {name:_data(out/name) for name in FILES}
    report = json.loads(raw["report.json"])
    answers = report.get("clarifications", [])
    if answers:
        raw["clarifications.json"] = _data(out/"clarifications.json")
    else:
        _require(not (out/"clarifications.json").exists() and not (out/"clarifications.json").is_symlink(),
                 "原单报告未登记已有的澄清历史。")
    hashes = {name:sha(data) for name,data in raw.items()}
    _require(all(name in hashes and hashes[name] == digest for name,digest in report.get("artifact_sha256", {}).items()),
             "原单记录的验收材料摘要与现有材料不符。")
    decisions = previous.get("_previous_answers", []) + ([previous["_answer"]] if "_answer" in previous else [])
    _require(previous["state"] == "finished" and previous["run_id"] == job.name
             and previous["_request_sha256"] == fingerprint and previous["result"] == report and decisions == answers,
             "原工单编号、请求、答复或阻塞报告不匹配。")
    if checkpoint is not None:
        _require(checkpoint["hashes"] == hashes, "原单模块发现材料与预览时的文件摘要不一致。")
    records = {name:json.loads(data) for name,data in raw.items()}
    android = records["android/report.json"]
    model = records["android/gradle-model.json"]
    task = records["android/task.json"]
    contract = records["contract.json"]
    base = report["base_commit"]
    _require(report["profile"] == "android" and report["workspace_type"] == "git"
             and report["workflow"] == "feature" and report["android_report"] == "android/report.json"
             and all(row["status"] == "blocked" and row["failed_stage"] == "discovery" for row in (report, android))
             and android["repository_id"] == report["workspace_id"] and android["run_id"] == task["id"]
             and android["base_commit"] == task["base_commit"] == model["base_commit"] == base,
             "原工单未停在 Android 模块发现阶段，或原报告与基线不匹配。")
    trace = report["model_discovery"]
    _require(trace == android["model_discovery"] and trace["status"] == "queried"
             and trace["method"] == "offline-gradle" and trace["artifact"] == "gradle-model.json"
             and trace["sha256"] == hashes["android/gradle-model.json"] and model["offline"] is True
             and model["model"]["projects"], "原单 Gradle 模型与发现报告不一致。")
    try:
        _check_contract(job, request, records, answers)
    except WorkflowError:
        # Source identifiers and model-generated text do not belong in a public error message.
        raise WorkflowError("原单验收条件、问题或历史答复与已冻结的需求来源不一致。") from None
    checks = [item["check"] for item in contract["acceptance"]]
    _require(task["acceptance"] == checks and task["requirement"] == (request["title"] or checks[0]),
             "Android 派单内容与原需求或验收条件不一致。")
    _check_baseline(request["config"], records, base)
    identity = dict(base_commit=base, hashes=hashes, acceptance_count=len(checks), clarification_count=len(answers))
    identity["checkpoint_id"] = sha(canonical([job.name, fingerprint, previous, identity]))
    if checkpoint is not None:
        _require(all(checkpoint[key] == value for key,value in identity.items()), "原单发现检查点与本轮不一致。")
    return identity, dict(contract=contract, standards=records["standards.json"], symbols=records["public-symbols.json"],
                          task=task, model=model["model"], clarifications=answers, report=report)


def _read(job, request, previous=None, checkpoint=None):
    try:
        if checkpoint is not None:
            key = checkpoint["checkpoint_id"]
            _require(SHA256.fullmatch(key), "原单发现检查点编号无效。")
            previous = json.loads(_data(job/"android-discovery"/key/"prior-status.json"))
        return _collect(job, request, previous, checkpoint)
    except WorkflowError:
        raise
    except (TypeError, KeyError, IndexError, AttributeError, ValueError, OSError, TimeoutExpired):
        raise WorkflowError("原单的模块发现材料缺失、格式损坏或无法读取。") from None


def freeze(job, request, previous):
    """Issue a small identity for the locked, stopped job. Never publish input documents."""
    _require(isinstance(previous, dict), "缺少原工单状态。")
    return _read(job, request, previous=previous)[0]


def load_frozen(job, request, checkpoint):
    """Revalidate once and return the same buffers the worker checked, independent of running status."""
    _require(isinstance(checkpoint, dict), "缺少原单发现检查点。")
    return _read(job, request, checkpoint=checkpoint)[1]
