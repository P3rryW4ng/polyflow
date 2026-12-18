"""Bind an Android repair to the last rejected patch, preserving prior attempts."""
from pathlib import Path
import json

from archive_job import _data
from common import WorkflowError, base_of, canonical, safe_path, save, sha
from lifecycle import review_attempt
from role_notes import rooms_for_job


INPUTS = ("contract.json", "project.json", "public-symbols.json", "sources.json", "standards.json")
FILES = INPUTS + (
    "report.json", "review.json", "review-context.json", "android/report.json",
    "android/discovery.json", "android/change.patch", "android/gradle-evidence.json",
)
REPAIR = Path("android-review-repair")


def attempt_dir(job, number):
    """The first delivery and its first repair keep their v0.1.4 paths."""
    if type(number) is not int or number < 1:
        raise WorkflowError("Android 工单轮次无效。")
    if number == 1:
        return job / "artifacts"
    parent = job / REPAIR
    if number > 2:
        parent = parent / f"attempt-{number}"
    return parent / "artifacts"


def artifact_dir(job, record):
    return attempt_dir(job, review_attempt(record))


def collect(out, hashes=None):
    names = list(FILES)
    if (out/"android/gradle-model.json").exists():
        names.append("android/gradle-model.json")
    data = {name:_data(out/name) for name in names}
    if hashes is not None and {name:sha(raw) for name,raw in data.items()} != hashes:
        raise WorkflowError("退回材料与已冻结的证据摘要不符。")
    records = {name:json.loads(raw) for name,raw in data.items() if name.endswith(".json")}
    evidence = records["android/gradle-evidence.json"]
    for task in evidence["tasks"]:
        for phase in ("baseline", "rejected", "candidate"):
            entry = task.get(phase)
            if entry:
                for name, digest in entry["xml_sha256"].items():
                    path = out/"android"/safe_path(entry["artifact_dir"])/safe_path(name)
                    if sha(_data(path)) != digest:
                        raise WorkflowError("退回轮次的 JUnit 报告与已记录的证据摘要不符。")
    return data, records


def freeze(job, request, status):
    if any(k in request for k in ("android_maintenance", "subtasks", "subtask_concurrency")):
        raise WorkflowError("这个续修入口适用于普通 Android 工单。")
    result = status.get("result",{})
    if (status.get("state") != "finished" or result.get("status") != "needs_changes"
            or result.get("profile") != "android" or result.get("failure_kind") != "review_changes_requested"):
        raise WorkflowError("工单当前没有可继续的普通 Android 终审退回。")
    source = review_attempt(status)
    data, records = collect(attempt_dir(job,source))
    previous = status.get("_review_repair")
    request_sha = sha(canonical(request))
    if previous and previous["request_sha256"] != request_sha:
        raise WorkflowError("工单原始需求或登记配置已改变。")
    base = result["base_commit"]
    patch = data["android/change.patch"]
    change_id = sha(canonical({"base_commit":base,"patch_sha256":sha(patch)}))
    evidence = records["android/gradle-evidence.json"]
    evidence_id = sha(canonical(evidence))
    review = records["review.json"]
    identity = {"change_id":change_id,"evidence_id":evidence_id}
    if previous:
        prior_review = {key:previous[key] for key in ("reason","change_id","evidence_id")}
        if (evidence.get("review_rework") != prior_review
                or any(sha(data[name]) != previous["files"][name] for name in INPUTS)):
            raise WorkflowError("本轮材料与上次冻结的验收条件或退回意见不符。")
    if (result != records["report.json"] or evidence["base_commit"] != base
            or (previous and previous["base_commit"] != base)
            or evidence["change_id"] != change_id or evidence["checks"].get("passed") is not True
            or review.get("approved") is not False
            or any(value.get(key) != ident for value in (result,review,records["review-context.json"]["binding"])
                   for key,ident in identity.items())):
        raise WorkflowError("无法绑定退回轮次的补丁、回归及终审裁决。")
    return {**identity, "attempt":source+1, "source_attempt":source, "base_commit":base, "reason":review["reason"],
            "request_sha256":request_sha, "files":{name:sha(raw) for name,raw in data.items()}}


def resume(job, request, checkpoint, meter):
    from android_bridge import run_android_job

    if checkpoint["request_sha256"] != sha(canonical(request)):
        raise WorkflowError("工单原始需求或登记配置已改变。")
    source = checkpoint.get("source_attempt", 1)
    number = checkpoint.get("attempt", 2)
    rejected = attempt_dir(job, source)
    out = attempt_dir(job, number)
    if source >= number:
        raise WorkflowError("返工来源必须是更早的退回轮次。")
    data, records = collect(rejected, checkpoint["files"])
    config = request["config"]
    repo = Path(config["workspace"]).resolve(strict=True)
    base = base_of(repo)
    if base != checkpoint["base_commit"]:
        raise WorkflowError("业务基线已改变，无法沿用原单的退回证据。")
    if out.resolve() != out:
        raise WorkflowError("返工产物路径无效。")
    out.mkdir(parents=True)
    for name in INPUTS:
        (out/name).write_bytes(data[name])
    review = records["review.json"]
    repair = {"plan":records["android/discovery.json"], "first_report":records["android/report.json"],
              "first_evidence":records["android/gradle-evidence.json"], "patch":data["android/change.patch"],
              "first_model":data.get("android/gradle-model.json"), "review":review}
    rooms = rooms_for_job(repo, config, meter=meter)
    rooms.review_rework = True
    previous = records["report.json"]
    report = {k:previous[k] for k in ("workspace_id","workspace_type","profile","base_commit")}
    try:
        report.update(run_android_job(repo,base,rooms,records["contract.json"],records["standards.json"],out,config,
                                      scope_request=request["title"],repair=repair,run_id=job.name))
    except (ValueError, OSError) as exc:
        report.update(status="blocked",failed_stage="delivery",reason=str(exc))
        rooms.check(report["reason"])
    report.update(model_calls=rooms.calls,isolation=rooms.audit,rework_attempt=number-1,
                  source_attempt=source)
    if report["status"] == "passed":
        names = INPUTS + ("evidence.json","review.json","change.patch","review-context.json")
        report["artifact_sha256"]={name:sha((out/name).read_bytes()) for name in names}
    save(out/"report.json",report)
    return report
