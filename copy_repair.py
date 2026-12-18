"""One bounded repair of a failed, explicitly approved TypeScript copy. No writes here."""
import os
from pathlib import Path
import tempfile

from archive_job import _data, _json
from common import STR, WorkflowError, canonical, make_patch, obj, save, sha, text_files
import business_diagnosis
import copy_business
import copy_typecheck
from delivery import delivery_summary
from impact_execution import repair_confirmed
import impact_writeback as writeback
from role_notes import rooms_for_job
from typescript_trace import require
from typescript_vitest import prepare
from writeback_target import resolve_target


def checkpoint(record, response):
    """A failed assertion, process crash or a different file is not proof of a code defect."""
    if (response["status"] != "regression_failed" or record.get("copy_repair")
            or record.get("copy_diagnosis")):
        return None
    result = response.get("regression") or {}
    check = result.get("typecheck") or {}
    diagnostics = check.get("diagnostics", [])
    report = record["result"]
    if result.get("attempt") != 1 or result.get("vitest_status") != "passed":
        return None
    business = result.get("business")
    if business:
        if check.get("status") != "passed" or diagnostics or business["status"] != "failed":
            return None
        file, code = business["case"]["file"], "business"
    elif check.get("status") == "failed" and len(diagnostics) == 1:
        file, code = diagnostics[0]["file"], diagnostics[0]["code"]
    else:
        return None
    if report["changed_sources"] != [file]:
        return None
    return dict(prior_candidate_id=report["change_id"], prior_evidence_id=report["evidence_id"],
                approval_id=response["approval_id"], report_sha256=sha(canonical(report)),
                regression_sha256=sha(canonical(result)), file=file, code=code)


def _prior(job, config, meta, *, live):
    """Rebuild V1 from its sealed inputs even after the copy has advanced to V2."""
    folder = job/"confirmed"/"artifacts"
    report = _json(folder/"report.json")
    target, receipts, kind = resolve_target(job.parent.parent, config, job, 1)
    require(kind == "copy" and meta["report_sha256"] == sha(canonical(report)), "原副本或报告已变化。")
    record = dict(result=report, delivery=delivery_summary(folder, report))
    plan, _, evidence, original, tested = writeback._validate(job, record, config, target)
    offer = writeback._offer(job, config, report, target)
    receipt = dict(offer, approval_id=sha(canonical(offer)))
    require(_json(receipts/"offered.json") == _json(receipts/"applying.json") == receipt,
            "原副本写回批准与当前项目不符。")
    summary = writeback._replay(receipts, receipt, tested, plan, evidence)
    require(summary["status"] == "failed" and checkpoint(record, dict(status="regression_failed",
            approval_id=receipt["approval_id"], regression=summary)) == meta, "原失败回执与返工依据不一致。")
    if live:
        require(writeback._written(target, offer, evidence) == tested, writeback.STALE)
    # Keep every test and config byte. Change just the production file in the control.
    control = tested | {meta["file"]:original[meta["file"]]}
    return tested, control, plan, summary.get("business", summary["typecheck"])


def _isolated(first, repeat, control):
    return (first["status"] == repeat["status"] == "failed" and control["status"] == "passed"
            and bool(first["diagnostics"]) and first["diagnostics"] == repeat["diagnostics"]
            and first["snapshot_sha256"] == repeat["snapshot_sha256"] != control["snapshot_sha256"]
            and all(first[k] == repeat[k] == control[k] for k in ("version", "lock_sha256", "command", "sources")))


def _matches(meta, finding):
    return (finding.get("classification") == "code" and finding.get("file") == meta["file"]
            and finding.get("code") == meta["code"] and bool(finding.get("reason", "").strip()))


def _diagnose(job, config, meta, root, meter):
    failed, control, plan, first = _prior(job, config, meta, live=True)
    pinned = _json(job/"request.json")["config"]
    rooms = rooms_for_job(pinned["workspace"], pinned, meter=meter)
    rooms.rework_reason = "copy_repair"
    rooms.stage = "tester"
    with tempfile.TemporaryDirectory(prefix="polyflow-diagnose-") as scratch:
        runner = prepare(Path(scratch).resolve()/"dependencies", failed, plan)
        if meta["code"] == "business":
            return failed, business_diagnosis.diagnose(job, root, runner, rooms, failed, control, first)
        for name in ("reproduce", "control"):
            (root/name).mkdir()
        repeat = copy_typecheck.run(runner, failed, root/"reproduce")
        clean = copy_typecheck.run(runner, control, root/"control")
    for name, files, result in (("reproduce", failed, repeat), ("control", control, clean)):
        copy_typecheck.verify(files, root/name, result)
    if not _isolated(first, repeat, clean):
        return failed, dict(classification="uncertain", reason="无法稳定复现同一错误，或仅还原改动后仍未通过。")
    observed = dict(original_error=first["diagnostics"], reproduction=repeat, control=clean)
    decision = rooms.call("tester", dict(contract=_json(job/"confirmed/artifacts/contract.json"),
        failed_source=text_files(failed,[meta["file"]]), control_source=text_files(control,[meta["file"]]),
        observed=observed, role_contract="仅判定副本回归失败的原因。Vitest 通过，类型检查失败。"
        "使用同一依赖重现，并只把变更的生产文件换回原版作为对照。结合诊断和两版代码独立判断。"
        "如确认是本轮代码引入的错误，classification 填 code，file 和 code 逐字引用诊断的路径和错误编号，"
        "reason 用中文给出具体依据和需要保留的行为。证据不足填 uncertain。不要提供补丁。"),
        obj(dict(classification={"type":"string","enum":["code","uncertain"]}, reason=STR, file=STR, code=STR)))
    if not _matches(meta, decision):
        return failed, dict(classification="uncertain", reason="测试岗未确认同一位置的代码缺陷。")
    return failed, dict(decision, observed=observed)


def run(job, config, meta, meter):
    root = job/"confirmed"/"repair"
    require(root.resolve() == root and not os.path.lexists(root), "返工现场已存在或路径不安全。")
    root.mkdir()
    try:
        failed, diagnosis = _diagnose(job, config, meta, root, meter)
        if meta.get("code") == "business" and diagnosis["classification"] != "uncertain":
            frozen, control, _, first = _prior(job, config, meta, live=True)
            business_diagnosis.verify(job, root, diagnosis, frozen, control, first)
    except (OSError, WorkflowError):
        diagnosis = dict(classification="uncertain", reason="无法核验失败现场或完成对照检查，未派发开发。")
    save(root/"diagnosis.json", diagnosis)
    if diagnosis["classification"] != "code":
        return None, diagnosis
    _prior(job, config, meta, live=True)
    report = repair_confirmed(job, config, root/"artifacts", failed, diagnosis, meter)
    _prior(job, config, meta, live=True)
    return report, diagnosis


def public_finding(job, config, response):
    """Only describe a non-code diagnosis while its immutable controls remain verifiable."""
    finding = response["copy_diagnosis"]
    if finding.get("classification") not in ("test", "environment"):
        return finding
    try:
        summary = response["copy_regression"]
        meta = checkpoint(dict(result=response["result"]), dict(status="regression_failed",
            approval_id=summary["approval_id"], regression=summary))
        root = job/"confirmed"/"repair"
        require(meta and meta["code"] == "business" and _json(root/"diagnosis.json") == finding,
                "当前报告与原诊断不一致。")
        failed, control, _, first = _prior(job, config, meta, live=True)
        business_diagnosis.verify(job, root, finding, failed, control, first)
        return {k:v for k,v in finding.items() if k != "observed"}
    except (KeyError, OSError, TypeError, ValueError):
        return dict(classification="uncertain", reason="现场或回执已变化，原有诊断不再适用。")


def verified_delta(job, config, meta, evidence, tested):
    """Check the chain and regenerate the exact incremental diff. Never reapply V1 tests."""
    root = job/"confirmed"/"repair"
    out = root/"artifacts"
    target, receipts, kind = resolve_target(job.parent.parent, config, job, 2)
    failed, control, _, first = _prior(job, config, meta, live=not os.path.lexists(receipts/"applying.json"))
    finding = _json(root/"diagnosis.json")
    require(kind == "copy" and _matches(meta, finding) and finding == evidence["repair_diagnosis"]
            and evidence["prior_candidate_id"] == meta["prior_candidate_id"]
            and evidence["prior_evidence_id"] == meta["prior_evidence_id"], "返工未绑定原单的失败与对照证据。")
    if meta["code"] == "business":
        business_diagnosis.verify(job, root, finding, failed, control, first)
    else:
        observed = finding["observed"]
        repeat, clean = observed["reproduction"], observed["control"]
        require(observed["original_error"] == first["diagnostics"] and _isolated(first, repeat, clean),
                "原编译错误或对照结果已变化。")
        copy_typecheck.verify(failed, root/"reproduce", repeat)
        copy_typecheck.verify(control, root/"control", clean)
    if copy_business.enabled(tested):
        business = evidence["business"]
        require(business["status"] == "passed" and copy_business.verify(tested, out/"business", business),
                "修正版本未通过原业务用例。")
    copy_typecheck.verify(tested, out/"typecheck", evidence["typecheck"])
    path = meta["file"]
    require(evidence["typecheck"]["status"] == "passed" and failed.keys() == tested.keys()
            and {p for p in tested if tested[p] != failed[p]} == {path}, "返工必须通过类型检查且仅变更原失败文件。")
    with tempfile.TemporaryDirectory(prefix="polyflow-verify-") as scratch:
        delta = make_patch(Path(scratch)/"delta", failed, {path:tested[path]})
    require(sha(delta) == evidence["repair_patch_sha256"] and _data(out/"repair.patch") == delta,
            "返工实际增量与已测差异不符。")
    return failed, delta
