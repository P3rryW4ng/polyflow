"""Freeze a rejected ordinary Android delivery and resume it exactly once."""
from pathlib import Path
import json

from archive_job import _data
from common import WorkflowError, base_of, canonical, save, sha
from rooms import Rooms


FILES = (
    "contract.json", "project.json", "public-symbols.json", "sources.json", "standards.json",
    "report.json", "review.json", "review-context.json", "android/report.json",
    "android/discovery.json", "android/change.patch", "android/gradle-evidence.json",
)
REPAIR = Path("android-review-repair")


def artifact_dir(job, record):
    return job / (REPAIR / "artifacts" if record.get("_review_repair") else Path("artifacts"))


def collect(out, hashes=None):
    names = list(FILES)
    if (out/"android/gradle-model.json").exists():
        names.append("android/gradle-model.json")
    data = {name:_data(out/name) for name in names}
    if hashes is not None and {name:sha(raw) for name,raw in data.items()} != hashes:
        raise WorkflowError("首轮退回材料与已冻结的证据摘要不符。")
    records = {name:json.loads(raw) for name,raw in data.items() if name.endswith(".json")}
    evidence = records["android/gradle-evidence.json"]
    for task in evidence["tasks"]:
        for phase in ("baseline", "candidate"):
            entry = task.get(phase)
            if entry:
                for name, digest in entry["xml_sha256"].items():
                    path = out/"android"/entry["artifact_dir"]/name
                    if not path.is_relative_to(out/"android") or sha(_data(path)) != digest:
                        raise WorkflowError("首轮 JUnit 报告与已记录的证据摘要不符。")
    return data, records


def freeze(job, request, status):
    if any(k in request for k in ("android_maintenance", "subtasks", "subtask_concurrency")):
        raise WorkflowError("这个续修入口适用于普通 Android 工单。")
    result = status.get("result",{})
    if (status.get("state") != "finished" or result.get("status") != "needs_changes"
            or result.get("profile") != "android" or result.get("failure_kind") != "review_changes_requested"):
        raise WorkflowError("工单当前没有可继续的普通 Android 终审退回。")
    data, records = collect(job/"artifacts")
    base = result["base_commit"]
    patch = data["android/change.patch"]
    change_id = sha(canonical({"base_commit":base,"patch_sha256":sha(patch)}))
    evidence = records["android/gradle-evidence.json"]
    evidence_id = sha(canonical(evidence))
    review = records["review.json"]
    identity = {"change_id":change_id,"evidence_id":evidence_id}
    if (result != records["report.json"] or evidence["base_commit"] != base
            or evidence["change_id"] != change_id or evidence["checks"].get("passed") is not True
            or review.get("approved") is not False
            or any(value.get(key) != ident for value in (result,review,records["review-context.json"]["binding"])
                   for key,ident in identity.items())):
        raise WorkflowError("无法绑定首轮补丁、回归及终审裁决。")
    return {**identity, "base_commit":base, "reason":review["reason"],
            "request_sha256":sha(canonical(request)), "files":{name:sha(raw) for name,raw in data.items()}}


def resume(job, request, checkpoint, meter):
    from android_bridge import run_android_job

    if checkpoint["request_sha256"] != sha(canonical(request)):
        raise WorkflowError("工单原始需求或登记配置已改变。")
    first = job/"artifacts"
    data, records = collect(first,checkpoint["files"])
    config = request["config"]
    repo = Path(config["workspace"]).resolve(strict=True)
    base = base_of(repo)
    if base != checkpoint["base_commit"]:
        raise WorkflowError("业务基线已改变，无法沿用原单的退回证据。")
    out = job/REPAIR/"artifacts"
    if out.resolve() != out:
        raise WorkflowError("返工产物路径无效。")
    out.mkdir(parents=True)
    names = ["contract.json","project.json","public-symbols.json","sources.json","standards.json"]
    for name in names:
        (out/name).write_bytes(data[name])
    review = records["review.json"]
    repair = {"plan":records["android/discovery.json"], "first_report":records["android/report.json"],
              "first_evidence":records["android/gradle-evidence.json"], "patch":data["android/change.patch"],
              "first_model":data.get("android/gradle-model.json"), "review":review}
    rooms = Rooms(repo,config["roles"],config.get("private_root"),meter=meter)
    rooms.review_rework = True
    first_result = records["report.json"]
    report = {k:first_result[k] for k in ("workspace_id","workspace_type","profile","base_commit")}
    try:
        report.update(run_android_job(repo,base,rooms,records["contract.json"],records["standards.json"],out,config,
                                      scope_request=request["title"],repair=repair,run_id=job.name))
    except (ValueError, OSError) as exc:
        report.update(status="blocked",failed_stage="delivery",reason=str(exc))
        rooms.check(report["reason"])
    report.update(model_calls=rooms.calls,isolation=rooms.audit,rework_attempt=1)
    if report["status"] == "passed":
        names.extend(["evidence.json","review.json","change.patch","review-context.json"])
        report["artifact_sha256"]={name:sha((out/name).read_bytes()) for name in names}
    save(out/"report.json",report)
    return report
