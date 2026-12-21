"""Execute a sealed impact preview or repair its approved copy in disposable snapshots."""
from contextlib import contextmanager
from dataclasses import dataclass
import json
import os
from pathlib import Path
import posixpath
import tempfile

from archive_job import _data, _json
from delivery import delivery_summary, verify_confirmed_evidence
from common import (FILES, HERE, STR, WorkflowError, blobs, canonical, git, make_patch, materialize, obj,
                    project_binding, save, sha, snapshot_digest, text_files)
import impact_preview
import impact_suite
import lifecycle
from policy import enforce, load_policy
from role_notes import rooms_for_job
import typescript_trace as trace
from typescript_trace import require
from typescript_vitest import PROFILE, prepare
import workflow
from workspace import view


STALE = "预览后源码、测试或项目基线发生变化，旧确认无效，请重新预览。"


def _inputs(job, report, preview_id):
    folder = job/"artifacts"
    require(report.get("status") == "impact_preview" and report.get("profile") == PROFILE
            and preview_id and preview_id == report.get("preview_sha256"), "预览标识不符，请重新查看原单。")
    preview = impact_preview._verified(folder, report)
    require(set(preview["inputs"]) == set(impact_preview.BOUND_INPUTS), "旧预览缺少确认依据，请重新预览。")
    reason = impact_preview.execution_limit(preview)
    require(not reason, reason)
    # Keep verified bytes in memory. Never recopy changed files after the check.
    inputs = {f:_data(folder/f) for f in impact_preview.BOUND_INPUTS}
    require(all(sha(body) == preview["inputs"][f] for f,body in inputs.items()), "预览输入已变化。")
    return preview, inputs


@contextmanager
def _pinned(config, preview, inputs):
    plan = json.loads(inputs["project.json"])
    standards = json.loads(inputs["standards.json"])
    require(load_policy(config) == standards["machine_rules"] and
            Path(config.get("standards", HERE/"standards.md")).read_text(encoding="utf-8") == standards["user"],
            "团队约束在预览后改变，请重新预览。")
    with view(config["workspace"]) as (repo, base, kind):
        require(base == preview["base"], STALE)
        if kind == "git":
            require(not git(repo,"status","--porcelain","--untracked-files=all").stdout, STALE)
        original = blobs(repo, base, plan["snapshot_files"])
        require(snapshot_digest(original) == preview["snapshot"], STALE)
        if kind == "git":
            # Index hints (assume-unchanged, skip-worktree) can hide local edits.
            for name,(body, executable) in original.items():
                path = repo/name
                require(path.resolve() == path and path.is_file() and path.read_bytes() == body
                        and os.access(path, os.X_OK) == executable, STALE)
        yield repo, original


def verify_confirmation(job, request, report, preview_id):
    """No state mutation, dependency installation or model call before this succeeds."""
    config = request["config"]
    preview, inputs = _inputs(job, report, preview_id)
    rooms_for_job(config["workspace"], config)
    try:
        with _pinned(config, preview, inputs):
            pass
    except (OSError, ValueError) as exc:
        if str(exc) == STALE:
            raise
        raise WorkflowError("无法核实预览时的项目和标准，旧确认无效，请重新预览。") from exc


def _expect(result, expected):
    """Match method identities, not just an exit code or a failure count."""
    cases = result["cases"]
    actual = {(c["source"], c["class_name"], c["method_name"]):c["status"] for c in cases}
    status = "tests_failed" if "failed" in expected.values() else "passed"
    require(expected and len(cases) == len(expected) and actual == expected and result["status"] == status
            and result["executed"] == len(expected) and not result["errors"] and not result["skipped"]
            and result["failures"] == sum(v == "failed" for v in expected.values()),
            "实测的用例、通过项或失败项与已确认预览不符，已停止。")


def _expected(rows, *, split=False, baseline=False, old=False, broken=False):
    expected = {}
    for row in rows:
        if old and row["action"] == "add":
            continue
        key = row["file"], row["suite"], row["split_title" if split else "title"]
        expected.setdefault(key, "passed")
        if ((baseline and row["action"] != "keep" and not row.get("compatibility"))
                or (broken and row.get("compatibility"))):
            expected[key] = "failed"
    return expected


def _domain_checks(runner, original, production, preview):
    """Temporary Vitest oracle: confirmed changes, otherwise the old pure function."""
    sources = {p:original[p] for p in runner.plan["production_files"]}
    steps = trace.parse(runner, sources, include_return=True)
    routes, chain = trace.resolve(steps)
    require(trace.parse(runner, sources | production, include_return=True) == steps,
            "开发改动改变了调用链、签名或静态可验证范围。")
    core = chain[-1]
    prior = core + ".before.ts"
    require(prior.casefold() not in {p.casefold() for p in original}, "临时对照路径冲突。")
    tests = runner.plan["test_files"]
    spec = tests[0]
    def module(path):
        name = posixpath.relpath(path, posixpath.dirname(spec))
        return json.dumps(name if name.startswith(".") else "./" + name)

    lines = ["import { test, expect } from 'vitest';",
             f'import {{ {steps[core]["name"]} as prior }} from {module(prior)};']
    changes = {row["input"]:row["expected"] for row in preview["changes"]}
    expected = {}
    for index, path in enumerate(chain):
        route = routes[path]
        lines.append(f'import {{ {route["name"]} as fn{index} }} from {module(path)};')
        for tag, args in route["calls"].items():
            title = route["name"] + " " + tag
            expected[spec, "", title] = "passed"
            old = "prior(" + impact_preview._args(routes[core]["calls"][tag]) + ")"
            value = json.dumps(changes[tag]) if tag in changes else old
            if route["prefix"]:
                value = json.dumps(route["prefix"]) + " + " + value
            lines.append(f'test("{title}", () => expect(fn{index}({impact_preview._args(args)}))'
                         f'.toBe({value}));')
    files = {p:v for p,v in original.items() if p not in tests}
    files.update(production)
    files[prior] = original[core]
    files[spec] = ("\n".join(lines) + "\n").encode(), False
    return files, expected


@dataclass(frozen=True)
class _Repair:
    files: dict
    diagnosis: dict
    evidence: dict

    def frozen_suite(self, original, plan, preview):
        """Only the failed production file can differ in the next candidate."""
        require(snapshot_digest(self.files) == self.evidence["candidate"]["snapshot_sha256"]
                and self.evidence["confirmed_plan"]["counts"] == preview["counts"],
                "待修副本与原单通过终审的快照或测试方案不一致。")
        paths = self.evidence["deliveries"]["tester"]["paths"]
        core = preview["layers"][-1]["file"]
        require(set(paths) <= set(plan["test_files"]) and set(self.files) == set(original)
                and {k for k,v in self.files.items() if original[k] != v} == {core, *paths},
                "副本测试或源码超出原单批准的变更范围。")
        return ({k:self.files[k] for k in paths},
                dict(counts=preview["counts"], assertions=self.evidence["tests"]))


def _check_repair(repair, runner, production, tests, tmp, out, rooms, evidence, shared):
    import copy_typecheck
    updated = repair.files | production
    require(evidence["deliveries"]["tester"] == repair.evidence["deliveries"]["tester"]
            and all(updated[p] == body for p,body in tests.items())
            and snapshot_digest(updated) == evidence["candidate"]["snapshot_sha256"],
            "返工候选与冻结的测试、实测源码不一致。")
    delta = make_patch(tmp/"repair", repair.files, production)
    require(delta, "返工未改变失败版本。")
    rooms.check(delta.decode())
    (out/"repair.patch").write_bytes(delta)
    (out/"typecheck").mkdir()
    receipt = copy_typecheck.run(runner, updated, out/"typecheck")
    require(receipt["status"] == "passed" and copy_typecheck.verify(updated, out/"typecheck", receipt),
            "返工候选未通过副本的类型检查，不能送审。")
    rooms.check(receipt)
    evidence.update(typecheck=receipt, repair_patch_sha256=sha(delta), repair_diagnosis=repair.diagnosis,
                    prior_candidate_id=repair.evidence["change_id"],
                    prior_evidence_id=sha(canonical(repair.evidence)))
    import copy_business
    if copy_business.enabled(updated):
        business = copy_business.run(runner, updated, out/"business")
        require(business["status"] == "passed" and copy_business.verify(updated, out/"business", business),
                "导致副本回归失败的业务用例仍未通过，停止送审。")
        rooms.check(business)
        evidence["business"] = business
        shared["review_scope"] += (" 独立核对业务用例的输入、需求原话、首版实际值、环境对照与修复后的实测值。"
                                   "确认同一业务用例已通过，不能仅凭编译通过批准。")
    shared["repair_diff"] = delta.decode()
    shared["review_scope"] += (" 这是写回后返工。diff 是原基线到新候选的完整差异，repair_diff 是失败副本到新候选的实际差异。"
                               "独立核对失败原因、修复依据、类型检查、完整回归和断言保留。不得依赖旧批准或放宽测试。")


def _work_items(preview):
    """Split by verified business input. All items that own the same function ship together."""
    core = preview["layers"][-1]
    items = []
    for rule in preview["changes"]:
        callers = [layer["function"] for layer in preview["layers"]
                   if any(d["input"] == rule["input"] and d["action"] in ("add", "update")
                          for d in layer["decisions"])]
        require(core["function"] in callers, "变更没有对应的共享函数测试。")
        items.append({**rule, "owner": core["file"], "covered_by": callers})
    return items


def _execute(repo, original, config, preview, checkpoint, inputs, out, rooms, steps, tmp, repair=None,
             *, review_retry=None):
    plan = json.loads(inputs["project.json"])
    contract = json.loads(inputs["contract.json"])
    standards = json.loads(inputs["standards.json"])
    base = preview["base"]
    rooms.stage = "checks"
    automatic = checkpoint.get("source") == "automatic" and not repair
    work_items = _work_items(preview) if automatic else []
    runner = prepare(tmp/"dependencies", original, plan)

    def check(phase, files):
        steps.append(phase)
        rooms.stage = "checks"
        work = tmp/phase
        materialize(work, files)
        result = runner.run(work, out/phase)
        require(all((work/p).read_bytes() == data for p,(data,_) in files.items()), "测试期间快照发生变化。")
        result["snapshot_sha256"] = snapshot_digest(files)
        rooms.check(result)
        save(out/phase/"checks.json", result)
        return result

    existing = check("original", original)
    require(existing["status"] == "passed" and not existing["skipped"], "原测试未全部通过。")
    if repair or review_retry:
        steps.append("frozen-tests")
        tests, inventory = (repair or review_retry).frozen_suite(original, plan, preview)
    else:
        rooms.stage = "tester"
        steps.append("tester")
        tests, inventory = impact_suite.propose(runner, original, preview, contract, rooms,
                                                requirements=json.loads(inputs["sources.json"]))
    rows = inventory["assertions"]
    enforce(standards["machine_rules"], tests)
    _expect(existing, _expected(rows, old=True))
    baseline = check("baseline", original | tests)
    _expect(baseline, _expected(rows, baseline=True))
    isolated = impact_suite.split_suite(inventory)
    before = check("individual_before", original | isolated)
    _expect(before, _expected(rows, baseline=True, split=True))
    require(before["failures"], "没有复现已确认的行为变化。")
    with _pinned(config, preview, inputs):
        pass

    shared = dict(contract=contract, standards=standards, public_context=text_files(original,plan["public_files"]),
                  project_architecture=plan["architecture"], confirmed_changes=preview["changes"])
    core = preview["layers"][-1]["file"]
    steps.append("developer")
    rooms.stage = "developer"
    source = (repair or review_retry).files if repair or review_retry else original
    guidance = ""
    if automatic:
        shared["work_items"] = work_items
        guidance = " 按 work_items 的业务输入拆分规则。它们修改同一函数，合成一份交付，保留其他调用方行为。"
    if review_retry:
        guidance += " 上一版被独立评审退回。仅按 public_review_feedback 修改同一函数，禁止修改测试。"
    if repair:
        shared["repair_diagnosis"] = repair.diagnosis
        issue = ("业务逻辑错误。兼容性用例来自 JS 调用，输入可能超出 TypeScript 声明，保留原签名和原有兜底行为"
                 if repair.diagnosis.get("code") == "business" else "类型检查错误")
        guidance = (f" 当前 sources 是已写回但副本回归失败的版本。仅修复 repair_diagnosis 对应的{issue}，"
                    "保留已确认的行为。禁止抑制或跳过类型检查，禁止更改签名、测试或配置。")

    def develop(current, failure=None):
        docs = dict(shared, sources=text_files(current, plan["production_files"]), owned_file=core,
                    role_contract=workflow.DEV_GUIDE +
                    "本单仅允许修改已确认的共享函数体，保持函数名、参数、签名、调用路径及其他行为。"
                    "沿用已有纯函数的 if、条件表达式和字面量返回。reason 解释调用方、影响依据和保留的行为。" + guidance)
        if review_retry:
            docs["public_review_feedback"] = review_retry.diagnosis["reason"]
        if failure:
            docs["prewrite_failure"] = failure
            docs["role_contract"] += (" 当前 sources 是写回前被拦截的首版。依据 prewrite_failure 修复遗漏的"
                                     "旧调用，保留已通过的分支、公开签名、测试和配置。禁止抑制类型检查。")
        answer = rooms.call("developer", docs, obj(dict(files=FILES, reason=STR)))
        changes = workflow.changes_for(answer, "developer", plan, current)
        require(set(changes) == {core} and answer["reason"].strip(), "开发交付超出确认边界或缺少调用依据。")
        if repair or preview.get("compatibility"):
            require(b"@ts-" not in changes[core][0].lower(), "禁止添加跳过类型检查的指令。")
        # No candidate import (including a diagnostic probe) before both checks.
        rooms.stage = "checks"
        enforce(standards["machine_rules"], changes | tests)
        return answer, changes, _domain_checks(runner, original, changes, preview)

    def suite(changes, domain_plan, prefix="", broken=False):
        probes, combinations = domain_plan
        candidate = check(prefix+"candidate", original | changes | tests)
        _expect(candidate, _expected(rows, broken=broken))
        after = check(prefix+"individual_after", original | changes | isolated)
        _expect(after, _expected(rows, split=True, broken=broken))
        domain = check(prefix+"domain", probes)
        _expect(domain, combinations)
        return dict(candidate=candidate, individual_after=after, domain=domain)

    developer, production, domain_plan = develop(source)
    guard = None
    if gap := preview.get("compatibility"):
        import preflight_probe
        from compatibility import compile_sources
        steps.append("preflight")
        rooms.stage = "checks"
        require(not repair, "预写回兼容回归不能重复自动返工。")
        probe = preflight_probe.check(runner, original | tests, original | tests | production, gap["case"], out)
        guard = dict(gap=gap, probe=probe)
        if probe["status"] == "code":
            require(not review_retry, "终审返工后兼容断言未通过，已达到自动返工上限。")
            rejected = out/"rejected"
            rejected.mkdir()
            _, frozen = workflow.delivery_patch(rooms, standards, original, production, tests, rejected)
            failed = suite(production, domain_plan, "rejected/", broken=True)
            failed_files = original | tests | production
            require(failed["candidate"]["failures"] == failed["individual_after"]["failures"] == 1
                    and gap["assessment"]["action"] == "add", "并非仅新增兼容断言失败，停止自动返工。")
            guard["rejected"] = dict(failed, deliveries=frozen, typecheck=compile_sources(runner, failed_files, rejected))
            save(rejected/"evidence.json", guard["rejected"])
            with _pinned(config, preview, inputs):
                pass
            steps.append("developer")
            rooms.stage = "developer"
            rooms.rework_reason = "implementation_rework"
            developer, production, domain_plan = develop(original | production, dict(case=gap["case"], actual=probe["actual"],
                quote=gap["assessment"]["quote"], reason="只还原源码即可通过，换无插件配置仍复现。"))
            rooms.rework_reason = None
            steps.append("preflight-retry")
            rooms.stage = "checks"
            guard["retry"] = preflight_probe.check(runner, original | tests, original | tests | production,
                                                   gap["case"], out, retry=True)
        guard["typecheck"] = compile_sources(runner, original | tests | production, out)
    patch, deliveries = workflow.delivery_patch(rooms, standards, original, production, tests, out)
    measured = suite(production, domain_plan)
    candidate, after, domain = (measured[k] for k in ("candidate","individual_after","domain"))
    with _pinned(config, preview, inputs):
        pass

    summary = dict(preview_id=checkpoint["preview_id"], counts=inventory["counts"],
                   assertions=after["executed"], combinations=domain["executed"])
    if automatic:
        summary["work_items"] = work_items
        summary["preserve_ids"] = preview["preserve_ids"]
        summary["review_rework"] = bool(review_retry)
        if review_retry:
            from delivery import prior_review_digest
            require(deliveries["tester"] == review_retry.evidence["deliveries"]["tester"],
                    "终审返工不得改变冻结测试。")
            summary["prior_evidence_id"] = sha(canonical(review_retry.evidence))
            summary["prior_review_sha256"] = prior_review_digest(out, review_retry.diagnosis)
    evidence = dict(base_commit=base, change_id=sha(canonical([base,sha(patch),contract,standards])),
        patch_sha256=sha(patch), gate=True, deliveries=deliveries, implementation=developer["reason"],
        confirmed_plan=summary, original=existing, baseline=baseline, candidate=candidate,
        individual_before=before, individual_after=after, domain=domain,
        tests=rows, snapshot_paths=sorted(original))
    shared.update(confirmed_preview=preview, tested_sources=text_files(original | production, plan["production_files"]),
                  review_scope="独立检查实际补丁与确认清单，只有 update 允许改旧预期，add 只可补建，keep 必须保留。"
                    "individual 分拆同一方法中的断言逐条运行。domain 逐层枚举可达输入，变更以确认值为准，其余对照旧核心与前缀。")
    if guard:
        evidence["preflight"] = guard
        summary["compatibility"] = dict(case=gap["case"], action=gap["assessment"]["action"],
                                        initial=guard["probe"]["actual"], repaired="retry" in guard)
        shared["review_scope"] += (" 请独立核对 preflight 的保留原文、基线、测试缺口与实参。"
            "新增的兼容断言在旧源码上应通过。null! 仅用于模拟没有类型约束的旧调用，执行时为真正的 null。"
            "如曾返工，核对失败位置、仅源码改变的对照、冻结测试与复测结果。只评审当前候选。")
    if repair:
        steps.append("typecheck")
        _check_repair(repair, runner, production, tests, tmp, out, rooms, evidence, shared)
    verify_confirmed_evidence(out, evidence)
    result = workflow.review_generic(repo,base,plan,rooms,contract,out,shared,patch,production,tests,evidence,steps)
    verify_confirmed_evidence(out, evidence)
    if (automatic and not review_retry and not (guard and "retry" in guard)
            and result["status"] == "needs_changes" and result.get("evidence_passed")
            and result.get("review_passed") is False):
        # The original tests and rejection survive even if the retry fails. The
        # reviewer of the next snapshot receives no previous verdict or reason.
        feedback = _json(out/"review.json")
        require(feedback["evidence_id"] == result["evidence_id"] and feedback["reason"].strip()
                and feedback["change_id"] == result["change_id"] and feedback["reason"] == result["reason"],
                "首审意见无法绑定到已测候选。")
        with _pinned(config, preview, inputs):
            pass
        previous = out.parent/"review-01"
        save(out/"decision.json", result)
        require(not os.path.lexists(previous), "首轮评审已存在，拒绝重复返工。")
        out.rename(previous)
        out.mkdir()
        for name, body in inputs.items():
            (out/name).write_bytes(body)
        steps.append("review_rework")
        rooms.review_rework = True
        if rooms.meter:
            rooms.meter.next_round("review_rework", feedback=feedback)
        retry = _Repair(original | tests | production, feedback, evidence)
        retry_dir = tmp/"review-rework"
        retry_dir.mkdir()
        result = _execute(repo, original, config, preview, checkpoint, inputs, out, rooms, steps,
                          retry_dir, review_retry=retry)
        result["prior_attempt"] = dict(status="needs_changes", evidence_id=feedback["evidence_id"])
        return result
    if repair:
        import copy_typecheck
        require(sha(_data(out/"repair.patch")) == evidence["repair_patch_sha256"]
                and copy_typecheck.verify(repair.files | production, out/"typecheck", evidence["typecheck"]),
                "返工差异或类型检查证据在评审期间改变。")
        if "business" in evidence:
            import copy_business
            copy_business.verify(repair.files | production, out/"business", evidence["business"])
    return result


def run_automatic(job, request, running, meter, report):
    """Continue a validated document plan without recording a user confirmation."""
    from common import utc_now
    require(request.get("automatic") is True and request.get("files") and running.get("_request_sha256"),
            "缺少原始自动派单依据。")
    lifecycle.check_request(running, request)
    preview_id = report["preview_sha256"]
    try:
        verify_confirmation(job, request, report, preview_id)
    except (ValueError, OSError) as exc:
        return dict(status="blocked", failed_stage="automatic_plan",
                    reason=str(exc) if isinstance(exc, WorkflowError) else "无法核实自动计划，已停止开发。")
    running["_confirmed_preview"] = dict(preview_id=preview_id, checked_at=utc_now(),
                                         source="automatic", report=report)
    meter.next_round("automatic_development", outcome="impact_preview")
    return run_confirmed(job, request, running, meter)


def run_confirmed(job, request, running, meter):
    out = lifecycle.artifacts(job, running)
    out.mkdir(parents=True, exist_ok=False)
    return _run(job, request["config"], out, running["_confirmed_preview"], meter)


def repair_confirmed(job, config, out, failed_files, diagnosis, meter):
    """Rebuild from the originally approved test files, never a new model-proposed suite."""
    pinned = _json(job/"request.json")["config"]
    require(project_binding(config) == project_binding(pinned), "返工所属项目与原单不符。")
    checkpoint = _json(job/"status.json")["_confirmed_preview"]
    folder = job/"confirmed"/"artifacts"
    report = _json(folder/"report.json")
    evidence = _json(folder/"evidence.json")
    delivery = delivery_summary(folder, report)
    require(report["evidence_id"] == sha(canonical(evidence))
            and delivery["confirmed_plan"]["preview_id"] == checkpoint["preview_id"]
            and snapshot_digest(failed_files) == evidence["candidate"]["snapshot_sha256"],
            "原终审、预览和失败副本不属于同一验收版本。")
    out.mkdir(parents=True, exist_ok=True)
    require(out.resolve() == out and not any(out.iterdir()), "返工证据须保存到全新目录。")
    return _run(job, pinned, out, checkpoint, meter, _Repair(failed_files, diagnosis, evidence))


def _run(job, config, out, checkpoint, meter, repair=None):
    report = {k:checkpoint["report"][k] for k in ("workspace_id","workspace_type","base_commit","profile")}
    acceptance = "automatic-plan" if checkpoint.get("source") == "automatic" else "confirm-preview"
    steps = ["copy-repair"] if repair else ["impact-preview", acceptance]
    report.update(status="blocked", workflow="impact-preview", workflow_steps=steps,
                  preview_id=checkpoint["preview_id"])
    rooms = None
    try:
        preview, inputs = _inputs(job, checkpoint["report"], checkpoint["preview_id"])
        rooms = rooms_for_job(config["workspace"], config, meter=meter)
        if repair:
            rooms.rework_reason = "copy_repair"
        rooms.stage = "inspect"
        with _pinned(config, preview, inputs) as (repo, original):
            for name, body in inputs.items():
                (out/name).write_bytes(body)
            with tempfile.TemporaryDirectory(prefix="polyflow-confirm-") as tmp:
                result = _execute(repo, original, config, preview, checkpoint, inputs,
                                  out, rooms, steps, Path(tmp).resolve(), repair)
            with _pinned(config, preview, inputs):
                pass
            require(all((out/name).read_bytes() == body for name,body in inputs.items()), "评审期间预览输入已改变。")
            report.update(result)
    except Exception as exc:
        message = getattr(exc, "public_message", None) or (str(exc) if isinstance(exc, WorkflowError) else type(exc).__name__)
        try:
            if rooms:
                rooms.check(message)
        except WorkflowError:
            message = "私有资料边界检查失败。"
        report.update(failed_stage=getattr(rooms, "stage", "inspect"), reason=message[:900])
    return workflow.seal_report(out, report, rooms)
