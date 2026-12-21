"""Common public evidence checks for snapshots and Git deliveries."""
import json
import re

import job_handoff
from common import WorkflowError, canonical, sha


def validate_snapshot(report, evidence, review, *, contract=None, standards=None):
    """An accepted snapshot must name one tested and approved change."""
    identity = report.get("change_id")
    digest = report.get("patch_sha256")
    if not (identity and digest and report.get("status") == "passed"
            and review.get("approved") is True and review.get("standards_met") is True
            and report.get("review_passed", True) is True and report.get("evidence_passed", True) is True
            and evidence.get("gate", True) is True and evidence.get("checks", {}).get("passed", True) is True
            and evidence.get("candidate", {}).get("status", "passed") == "passed"
            and review.get("change_id") == identity == evidence.get("change_id")
            and report.get("evidence_id") == review.get("evidence_id") == sha(canonical(evidence))
            and report.get("artifact_sha256", {}).get("change.patch") == digest
            and evidence.get("patch_sha256", digest) == digest
            and evidence.get("base_commit") == report.get("base_commit", evidence.get("base_commit"))):
        raise WorkflowError("补丁、测试证据和终审批准未绑定到同一有效版本。")
    if report.get("profile") == "android" and report.get("base_commit"):
        expected = sha(canonical({"base_commit":report["base_commit"], "patch_sha256":digest}))
        if expected != identity:
            raise WorkflowError("Android 补丁与受测快照不一致。")
    elif report.get("profile") and contract is not None and standards is not None:
        expected = sha(canonical([report["base_commit"], digest, contract, standards]))
        if expected != identity:
            raise WorkflowError("受测快照与基线、补丁、需求或标准不一致。")


class StaleDelivery(ValueError):
    def __init__(self, candidate, reviewed):
        super().__init__("测试或终审提交与候选提交不一致。")
        self.commits = (job_handoff._commit(candidate), job_handoff._commit(reviewed))


class MissingDeliveryEvidence(ValueError):
    pass


def _gradle_candidate_counts(evidence):
    """Read candidate JUnit counts from the verified runner evidence."""
    rows = evidence.get("tasks")
    if not isinstance(rows,list) or not rows:
        return None
    counts = {"executed":0,"failures":0,"skipped":0}
    for row in rows:
        run = row.get("candidate") if isinstance(row,dict) else None
        if (not isinstance(run,dict) or run.get("status")!="passed"
                or any(type(run.get(key)) is not int or run[key]<0 for key in counts)
                or run["executed"]==0 or run["failures"]!=0):
            return None
        for key in counts:
            counts[key] += run[key]
    return {"status":"passed",**counts,"errors":0}


def _patch_subject(report, evidence, review, contract, standards):
    validate_snapshot(report, evidence, review, contract=contract, standards=standards)
    subject = {"kind":"patch_snapshot"}
    change = evidence.get("change_id")
    evidence_id = sha(canonical(evidence))
    if (isinstance(change,str) and re.fullmatch(r"[0-9a-f]{64}",change)
            and change==report.get("change_id")==review.get("change_id")
            and evidence_id==report.get("evidence_id")==review.get("evidence_id")):
        subject.update(candidate_id=change,evidence_id=evidence_id)
    return subject


def _public_call_trace(trace):
    """Publish only a bounded sequence of identifiers, never source text or paths."""
    if isinstance(trace, dict) and trace.get("state") == "resolved":
        names = trace.get("functions")
        if (isinstance(names, list) and 2 <= len(names) <= 12
                and all(isinstance(name, str) and re.fullmatch(r"[A-Za-z_$][A-Za-z0-9_$]{0,63}", name)
                        for name in names)):
            return {"state": "resolved", "functions": names}
    return {"state": "unresolved"}


def _vitest_additions(evidence, project):
    """Count the declared cases once, even when a case verifies multiple conditions."""
    cases = evidence["tests"]
    existing = project.get("test_files")
    changes = evidence.get("deliveries", {})
    added = changes.get("tester", {}).get("paths", [])
    sources = changes.get("developer", {}).get("paths", [])
    if not (cases and existing and added and sources and set(existing).isdisjoint(added + sources)):
        return None
    acceptance = set()
    failures = 0
    for case in cases:
        if (case.get("source") not in added or case.get("candidate") != "passed"
                or type(case.get("failed_before")) is not bool or not case.get("acceptance_ids")):
            return None
        acceptance.update(case["acceptance_ids"])
        failures += case["failed_before"]
    return {"acceptance_count": len(acceptance), "baseline_failed": failures, "candidate_passed": len(cases)}


def _verify_suite(folder, evidence, phases):
    from archive_job import _data, _json
    for role in ("developer", "tester"):
        if sha(_data(folder/f"{role}.patch")) != evidence["deliveries"][role]["sha256"]:
            raise ValueError("分岗补丁与送审版本不一致。")
    for phase in phases:
        check = evidence[phase]
        if (_json(folder/phase/"checks.json") != check or
                sha(_data(folder/phase/"vitest.json")) != check["case_artifact_sha256"]):
            raise ValueError("Vitest 原始回执与送审证据不一致。")


def _verify_confirmed_suite(folder, evidence):
    _verify_suite(folder, evidence, ("original", "baseline", "candidate", "individual_before", "individual_after", "domain"))
    if "preflight" in evidence or "compatibility" in evidence.get("confirmed_plan", {}):
        import compatibility
        compatibility.verify(folder, evidence)
        if rejected := evidence["preflight"].get("rejected"):
            _verify_suite(folder/"rejected", rejected, ("candidate", "individual_after", "domain"))


def _prior_review(folder):
    """Only a first delivery can have one rejected sibling. Never take a path from evidence."""
    from archive_job import _data
    if folder.name != "artifacts" or folder.parent.name != "confirmed" or folder.resolve() != folder:
        raise WorkflowError("首审记录不在原工单的交付目录。")
    previous = folder.with_name("review-01")
    files = {name: _data(previous/name) for name in
             ("review.json", "review-context.json", "decision.json", "evidence.json")}
    digest = sha(canonical({name: sha(body) for name, body in files.items()}))
    return previous, files, digest


def prior_review_digest(folder, feedback):
    _, files, digest = _prior_review(folder)
    if json.loads(files["review.json"]) != feedback:
        raise WorkflowError("返工期间首审意见发生变化。")
    return digest


def verify_confirmed_evidence(folder, evidence):
    """Check each tested version independently, including a rejected first review."""
    from archive_job import _data, _json
    _verify_confirmed_suite(folder, evidence)
    plan = evidence.get("confirmed_plan", {})
    if not plan.get("review_rework"):
        return
    from impact_preview import BOUND_INPUTS
    from workflow import check_review
    previous, files, digest = _prior_review(folder)
    if digest != plan["prior_review_sha256"] or any(
            _data(previous/name) != _data(folder/name) for name in BOUND_INPUTS):
        raise WorkflowError("首审回执或返工依据已改变。")
    first = json.loads(files["evidence.json"])
    review = json.loads(files["review.json"])
    decision = json.loads(files["decision.json"])
    audit = json.loads(files["review-context.json"])
    first_id = sha(canonical(first))
    binding = audit["binding"]
    if not (first_id == plan["prior_evidence_id"] == decision["evidence_id"] == binding["evidence_id"]
            and first["change_id"] == decision["change_id"] == binding["change_id"] != evidence["change_id"]
            and first["base_commit"] == binding["base_commit"] == evidence["base_commit"]
            and first["candidate"]["snapshot_sha256"] == binding["snapshot_sha256"]
            and binding["snapshot_sha256"] != evidence["candidate"]["snapshot_sha256"]
            and sha(_data(previous/"change.patch")) == first["patch_sha256"]
            and first["patch_sha256"] == decision["patch_sha256"] == binding["patch_sha256"]):
        raise WorkflowError("首审回执与原受测候选不一致，或返工未改变候选。")
    if not (audit["status"] == "completed" and audit["review_sha256"] == sha(canonical(review))
            and decision["status"] == "needs_changes" and decision["reason"] == review["reason"]
            and decision["evidence_passed"] is True and decision["review_passed"] is False
            and not check_review(review, _json(folder/"contract.json"), first["change_id"], first_id)):
        raise WorkflowError("无法核实首审的退回意见。")
    prior = first["confirmed_plan"]
    if not (prior["review_rework"] is False and "retry" not in first.get("preflight", {})
            and all(prior[k] == plan[k] for k in ("preview_id", "counts", "work_items"))
            and first["deliveries"]["tester"] == evidence["deliveries"]["tester"]
            and first["tests"] == evidence["tests"]):
        raise WorkflowError("返工的计划或冻结测试与首审不一致。")
    _verify_confirmed_suite(previous, first)


def delivery_summary(folder,report):
    """Expose the accepted public evidence to a chat without filesystem permissions."""
    from archive_job import _data
    def verified(name,raw=False):
        data=_data(folder/name)
        if sha(data)!=report["artifact_sha256"][name]:
            raise ValueError("公开交付材料在验收后有变化。")
        return data if raw else json.loads(data)
    contract=verified("contract.json")
    sources=verified("sources.json")
    project=verified("project.json")
    evidence=verified("evidence.json")
    review=verified("review.json")
    source_names={s["id"]:d["name"] for d in sources for s in d["segments"]}
    index=verified("public-symbols.json") if "public-symbols.json" in report["artifact_sha256"] else []
    targets={row["id"]:row for row in index}
    terms=[{**b,"target":targets.get(b["target_id"]),"documents":list(dict.fromkeys(source_names[r] for r in b["refs"]))}
           for b in contract["bindings"]]
    if report.get("profile") == "android-maintenance":
        checks = {"regression":evidence["regression"], "device":evidence["device"], "baseline":evidence["baseline"]}
    elif "candidate" in evidence:
        fields=("status","executed","failures","errors","skipped","tested_commit")
        counts={phase:{k:evidence[phase].get(k) for k in fields}
                for phase in ("original","baseline","candidate","targeted") if phase in evidence}
        checks={**counts,"cases":evidence["tests"]}
    else:
        checks={"gradle_tasks":evidence["checks"]["tasks"]}
        if candidate_counts := _gradle_candidate_counts(evidence):
            checks["candidate"] = candidate_counts
    patch=verified("change.patch",raw=True).decode("utf-8")
    delivery = {"summary":contract["summary"],"terms":terms,"acceptance":contract["acceptance"],
            "diff":{"text":patch[:16000],"complete":len(patch)<=16000,"path":"change.patch"},
            "actual_tests":checks,"review":review,"material_files":sorted(report["artifact_sha256"])}
    commit = evidence.get("candidate_commit")
    if report.get("candidate_commit") is not None and commit != report["candidate_commit"]:
        if commit is None:
            raise MissingDeliveryEvidence("缺少候选提交的测试证据。")
        raise StaleDelivery(report["candidate_commit"], review.get("commit"))
    if report.get("profile") == "polyflow-native-unittest":
        if (evidence.get("gate") is not True or report.get("evidence_passed") is not True
                or report.get("review_passed") is not True or evidence["candidate"].get("status") != "passed"
                or ("targeted" in evidence and evidence["targeted"].get("status") != "passed")):
            raise ValueError("当前候选的测试或终审尚未通过。")
    if commit is not None:
        if review.get("commit") is None or any(
            evidence[phase].get("tested_commit") is None for phase in ("candidate","targeted") if phase in evidence
        ):
            raise MissingDeliveryEvidence("缺少测试或终审绑定的提交。")
        if review.get("commit") != commit or any(
            evidence[phase].get("tested_commit") != commit for phase in ("candidate","targeted") if phase in evidence
        ):
            raise StaleDelivery(commit, review.get("commit"))
        if (not review.get("approved") or not review.get("standards_met")
                or not sha(canonical(evidence)) == review.get("evidence_id") == report.get("evidence_id")
                or not evidence.get("change_id") == review.get("change_id") == report.get("change_id")
                or not evidence.get("patch_sha256") == report.get("patch_sha256") == report["artifact_sha256"]["change.patch"]):
            raise ValueError("终审、测试证据或补丁与该提交的交付记录不一致。")
        delivery["candidate_commit"] = commit
        delivery["acceptance_subject"] = {"kind":"git_commit"}
    elif review.get("commit") is None:
        standards = verified("standards.json") if "standards.json" in report["artifact_sha256"] else None
        delivery["acceptance_subject"] = _patch_subject(report,evidence,review,contract,standards)
        if "confirmed_plan" in evidence:
            verify_confirmed_evidence(folder, evidence)
            delivery["confirmed_plan"] = evidence["confirmed_plan"]
        if report.get("profile") == "typescript-vitest" and "call_trace" in evidence:
            delivery["call_trace"] = _public_call_trace(evidence["call_trace"])
            if additions := _vitest_additions(evidence, project):
                checks["additions"] = additions
    else:
        raise StaleDelivery(None, review["commit"])
    if "review-context.json" in report["artifact_sha256"]:
        audit = verified("review-context.json")
        delivery["review_sources"] = {key: audit[key] for key in ("binding", "requests", "deliveries")}
    return delivery
