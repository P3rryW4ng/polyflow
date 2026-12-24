"""Verify an Android development draft with the pinned project's own unit tests."""
from pathlib import Path
import re
import sys
import tempfile
import xml.etree.ElementTree as ET

from android_draft_pin import load_draft
from android_slice import _call, _reserve
from archive_job import _data, _json
from common import STR, WorkflowError, blobs, canonical, git, make_patch, obj, safe_path, save, sha
from lifecycle import artifacts
from policy import enforce
from provider_common import ModelCallError
from role_notes import rooms_for_job
from workflow import REVIEW_GUIDE, check_review, review_schema
from android_scope import DRAFT

PASSED = "native_draft_passed"
ASSERTION = re.compile(r"(?:^|[.])(?:AssertionError|ComparisonFailure|AssertionFailedError|ArrayComparisonFailure)$")
BUILD_KEYS = ("android_gradle", "gradle_version", "java_home", "sdk_root", "gradle_bin", "readonly_modules_cache")


def build_config(config):
    return {k:config[k] for k in BUILD_KEYS if k in config}


def identity(data):
    return sha(canonical(data))


def paths_for_tests(repo, base, roots, sources):
    names = {Path(p).stem.casefold() for p in sources}
    inventory = git(repo, "ls-tree", "-r", "--name-only", "-z", base, "--", *roots).stdout.decode().split("\0")
    available = [p for p in inventory if p.endswith((".kt", ".java"))]
    preferred = sorted(available, key=lambda p:(not any(n in Path(p).stem.casefold() for n in names),p))
    selected = {}
    for path in preferred[:30]:
        row = blobs(repo,base,[path])[path]
        if len(row[0]) <= 30_000 and sum(len(b[0]) for b in selected.values()) + len(row[0]) <= 110_000:
            selected[path] = row
    return selected


def contract_scope(frozen, pin):
    chosen = set(pin["acceptance_ids"])
    if pin.get("focus_id"):
        chosen = {pin["focus_id"]}
    originals = frozen["contract"]["acceptance"]
    included = [r for r in originals if r["id"] in chosen and r["verification"] != "policy"]
    if not included or not any(r["verification"] == "test" for r in included):
        raise WorkflowError("草稿没有可执行的原单行为验收。")
    first = frozen["plan"]["first_step"]
    # Keep original IDs and original evidence. Approval expressly covers only the
    # portion delivered by discovery, not each clause of the wider contract.
    checks = [{**r, "check":r["check"]+"\n本次仅验原草稿交付范围："+first["goal"]} for r in included]
    limits = [r["id"] for r in originals if r["id"] not in chosen]
    return {"acceptance":checks}, limits


def details(artifact, row):
    failures = []
    for xml, expected in row["xml_sha256"].items():
        raw = _data(artifact/safe_path(row["artifact_dir"])/safe_path(xml))
        if sha(raw) != expected:
            raise WorkflowError("JUnit 原始报告已变化。")
        for case in ET.fromstring(raw).iter("testcase"):
            for finding in list(case):
                if finding.tag not in {"failure","error"}:
                    continue
                failures.append(dict(class_name=case.get("classname",""), method_name=case.get("name",""),
                    type=finding.get("type",""), message=(finding.get("message") or "")[:320]))
    return failures


def _phase(out, name, repo, base, route, settings, roots, environment, files, rooms):
    from android_engine import gradle_phase
    from gradle_model import export_baseline, failure_detail
    relative = "gradle/" + name
    class Observer:
        def check_public(self, value):
            if rooms is not None:
                rooms.check(value)
    with tempfile.TemporaryDirectory(prefix="polyflow-native-draft-") as tmp:
        work = Path(tmp).resolve()
        export_baseline(repo,base,work,roots,environment)
        result = gradle_phase(work, files, {**route,"role":"changed"}, settings, out, relative, Observer())
    log = out/relative/"gradle.log"
    command = out/relative/"gradle-command.json"
    result["command"] = _json(command) if command.is_file() else None
    result["failure_details"] = details(out,result)
    if result["status"] == "error" and log.is_file():
        result["summary"] = failure_detail(log) or result.get("summary")
    save(out/relative/"gradle.json",result)
    return result


def case_ids(rows, status=None):
    return {(r["class_name"],r["method_name"]) for r in rows if status is None or r.get("status")==status}


def test_gate(history, baseline, candidate, control, expected):
    if any(row["status"] == "error" or row["executed"] == 0 for row in (history,baseline,candidate,control)):
        raise WorkflowError("Gradle 未执行到全部实测阶段；编译、环境以及零用例结果不能作为行为证据。")
    baseline_assertions = case_ids([r for r in baseline["failure_details"] if ASSERTION.search(r["type"])])
    control_assertions = case_ids([r for r in control["failure_details"] if ASSERTION.search(r["type"])])
    historical_failures = case_ids(history["cases"],"failed")
    if (candidate["status"] != "passed" or not expected <= case_ids(candidate["cases"], "passed") or
            not case_ids(history["cases"],"passed") <= case_ids(candidate["cases"],"passed")):
        raise WorkflowError("候选有失败、声明用例未通过，或原本通过的历史测试没有继续通过。")
    baseline_executed = case_ids(baseline["cases"]) - case_ids(baseline["cases"],"skipped")
    control_executed = case_ids(control["cases"]) - case_ids(control["cases"],"skipped")
    if not expected <= baseline_executed & control_executed:
        raise WorkflowError("同一组声明用例未在原版、候选和错误对照上全部执行。")
    if not (baseline_assertions - historical_failures) & expected:
        raise WorkflowError("原版未出现一条可归因于本次验收的业务断言失败。")
    if not control_assertions & expected:
        raise WorkflowError("错误候选没有触发其声明用例的业务断言。")


def _prior_attempt(job, pin):
    if pin["attempt"] == 1:
        return None, None
    previous = artifacts(job, {"_android_slice":{**pin,"attempt":pin["attempt"]-1}})
    frozen_status = _json(artifacts(job, {"_android_slice":pin}).parent/"prior-failure.json")
    return previous, frozen_status.get("result")


def _production(job, pin, frozen, scope, rooms, prior, previous):
    from android_engine import edits

    production = {p:(source.encode(),False) for p,source in frozen["sources"].items()}
    if prior and previous and "production_sha256" in previous:
        declared = _json(prior/"production.json")
        if identity(declared) != previous["production_sha256"] or set(declared) != set(production):
            raise WorkflowError("上轮生产候选与返工回执不一致。")
        production = {p:(source.encode(),False) for p,source in declared.items()}
    if not previous or previous.get("status") != "needs_changes":
        return production
    review = _json(prior/"review.json")
    if (sha(_data(prior/"review.json")) != previous["review_sha256"]
            or check_review(review,scope,previous["change_id"],previous["evidence_id"])):
        raise WorkflowError("上轮没有一致的独立评审退回。")

    def validate(answer):
        if answer["read_more"]:
            raise WorkflowError("本轮只修改原草稿已批准的生产文件范围。")
        try:
            changed = edits(answer,frozen["production_roots"],production,"developer")
        except ValueError as exc:
            raise WorkflowError(str(exc)) from exc
        if not set(changed) <= set(production):
            raise WorkflowError("本轮只修改原草稿已批准的生产文件范围。")
        candidate = {**production,**changed}
        if all(candidate[p] == frozen["originals"].get(p) for p in candidate):
            raise WorkflowError("返工后的生产补丁为空。")
        enforce(frozen["standards"]["machine_rules"],candidate)
        return candidate

    rooms.review_rework = True
    try:
        answer = _call(rooms,"developer",{
            "contract":scope, "clarifications":frozen["clarifications"], "standards":frozen["standards"],
            "goal":frozen["plan"]["first_step"]["goal"], "review":review, "read_options":[],
            "production_sources":{p:v[0].decode() for p,v in production.items()},
            "role_contract":"处理上轮真实终审意见。只交付更改过的原草稿生产文件，保留其他已验证范围，read_more 为空。"
        },DRAFT,validate)
    finally:
        rooms.review_rework = False
    save(artifacts(job, {"_android_slice":pin})/"repair-developer.json",answer)
    return validate(answer)


def _patch(originals, changes):
    with tempfile.TemporaryDirectory(prefix="polyflow-native-patch-") as temp:
        return make_patch(Path(temp)/"patch", originals, changes)


def _review(out, rooms, frozen, pin, scope, answer, results, patch, change_id, evidence_id, summary, prior=None):
    repair = out/"repair-developer.json"
    if not repair.is_file() and prior:
        repair = prior/"repair-developer.json"
    developer_decision = _json(repair)["decision"] if repair.is_file() else frozen["developer_decision"]
    review = _call(rooms,"reviewer",{
        "contract":scope,"original_acceptance":[r for r in frozen["contract"]["acceptance"] if r["id"] in pin["acceptance_ids"]],
        "clarifications":frozen["clarifications"],"standards":frozen["standards"],"actual_patch":patch.decode(),
        "developer_decision":developer_decision,"tester_decision":answer["decision"],
        "fault":answer["fault"]["reason"],"test_results":results,"evidence_id":evidence_id,"change_id":change_id,
        "role_contract":REVIEW_GUIDE+" 专门核对局部稿件是否符合原文、是否漏调用方、历史断言有无放宽。"
            "使用本消息内的实际差异和测试证据直接提交结构化评审。不要调用工具、运行命令或请求文件。"
            "说明已测范围及其余条件。批准只对应实际 Gradle 单测范围。"
    },review_schema(scope,change_id,evidence_id),lambda r:check_review(r,scope,change_id,evidence_id))
    save(out/"review.json",review)
    accepted = check_review(review,scope,change_id,evidence_id)
    result = {**summary,"status":PASSED if accepted else "needs_changes","reason":review["reason"],
              "change_id":change_id,"evidence_id":evidence_id,"review_sha256":sha(_data(out/"review.json")),
              "review_passed":accepted,"tests":{k:results["candidate"][k] for k in ("executed","failures","skipped")}}
    if not accepted:
        result.update(failed_stage="reviewer",failure_kind="review_changes_requested")
    return result


def _review_input(out, prior, previous, repo, frozen, pin, scope):
    from android_engine import edits, expected_methods

    evidence = _json(prior/"evidence.json")
    patch = _data(prior/"change.patch")
    answer = _json(prior/"tester.json")
    production = _json(prior/"production.json")
    results = evidence["phases"]
    change_id = identity(dict(base_commit=pin["base_commit"],pin_id=pin["pin_id"],patch_sha256=sha(patch)))
    eid = identity(evidence)
    if (set(results) != {"history","baseline","candidate","control"}
            or identity(production) != previous.get("production_sha256")
            or set(production) != set(frozen["sources"]) or _json(prior/"scope.json") != scope
            or sha(_data(prior/"scope.json")) != evidence["scope_sha256"]
            or sha(_data(prior/"tester.json")) != evidence["test_plan_sha256"]
            or evidence["change_id"] != change_id
            or previous.get("change_id",change_id) != change_id or previous.get("evidence_id",eid) != eid
            or previous["phase_results"] != {k:phase_summary(v) for k,v in results.items()}):
        raise WorkflowError("此前的受测候选与评审重试证据不一致。")
    # Verify all JUnit bytes from the frozen test attempt before reusing them.
    for name, phase in results.items():
        directory = f"gradle/{name}"
        if (phase["artifact_dir"] != directory or phase["task"] != pin["test_route"]["task"]
                or _json(prior/directory/"gradle.json") != phase or details(prior, phase) != phase["failure_details"]):
            raise WorkflowError("此前原生 Gradle 证据已改变。")

    base, route = pin["base_commit"], pin["test_route"]
    original_tests = paths_for_tests(repo,base,frozen["test_roots"],production)
    test_edits = edits(answer,frozen["test_roots"],original_tests,"tester")
    ids = [r["id"] for r in scope["acceptance"] if r["verification"]=="test"]
    expected, _ = expected_methods(answer,test_edits,original_tests,{route["task"]:route},ids,require_new=False)
    test_gate(**results,expected=expected[route["task"]])
    enforce(frozen["standards"]["machine_rules"],[*production,*test_edits])
    rebuilt = _patch({**frozen["originals"],**{p:original_tests[p] for p in test_edits if p in original_tests}},
                     {**{p:(body.encode(),False) for p,body in production.items()},**test_edits})
    if rebuilt != patch:
        raise WorkflowError("此前补丁无法从已验生产代码和测试重建。")

    files = ["evidence.json","change.patch","tester.json","scope.json","production.json"]
    if (prior/"repair-developer.json").is_file():
        files.append("repair-developer.json")
    for phase in results.values():
        parent = phase["artifact_dir"]
        files.extend(parent+"/"+name for name in ("gradle.json","gradle-command.json","gradle.log",*phase["xml_sha256"]))
    for name in files:
        target = out/safe_path(name)
        target.parent.mkdir(parents=True,exist_ok=True)
        target.write_bytes(_data(prior/safe_path(name)))
    return answer, results, patch, change_id, eid


def resume(job, request, pin, meter, config):
    from android_engine import edits, expected_methods, test_delivery_schema
    from android_discovery import DiscoveryError
    from gradle_model import local_dependency_roots
    from gradle_project import resolve

    out = artifacts(job, {"_android_slice":pin})
    first = artifacts(job, {"_android_slice":{**pin,"attempt":1}}).parent
    previous = _json(first/"prior-status.json")
    frozen = load_draft(job,request,pin,previous)
    repo = Path(request["config"]["workspace"])
    base, route = pin["base_commit"], pin["test_route"]
    rooms = rooms_for_job(repo,request["config"],meter=meter)
    scope, deferred = contract_scope(frozen,pin)
    summary = dict(profile="android",module=pin["module"],base_commit=base, draft_sha256=pin["draft_sha256"],
                   acceptance_ids=[r["id"] for r in scope["acceptance"]], remaining_acceptance_ids=deferred,
                   validation_scope=frozen["plan"]["first_step"]["goal"],
                   limits="验收仅覆盖受测单模块草稿。设备、外部协议和其余验收条件仍待验证。",
                   gradle_task=route["task"], changed_sources=sorted(frozen["sources"]))
    save(out/"scope.json",scope)
    stage = "environment"
    try:
        settings = build_config(config)
        if identity(settings) != pin["build_config_sha256"]:
            raise WorkflowError("登记的 Gradle 环境在续办后改变。")
        environment = resolve(repo,base,settings["android_gradle"]) if "android_gradle" in settings else None
        prior, previous_result = _prior_attempt(job,pin)
        if (previous_result and previous_result.get("failed_stage") == "reviewer"
                and previous_result.get("failure_kind") == "model_call_failed"):
            stage = "review_checkpoint"
            answer, results, patch, change_id, evidence_id = _review_input(
                out,prior,previous_result,repo,frozen,pin,scope)
            summary.update(change_id=change_id,evidence_id=evidence_id,
                           phase_results=previous_result["phase_results"],
                           production_sha256=previous_result["production_sha256"],
                           reviewed_test_attempt=previous_result.get("reviewed_test_attempt",pin["attempt"]-1))
            stage = "reviewer"
            result = _review(out,rooms,frozen,pin,scope,answer,results,patch,change_id,evidence_id,summary,prior)
            load_draft(job,request,pin,previous)
            save(out/"report.json",result)
            return result
        roots = local_dependency_roots(repo,base)
        settings.update(use_installed_toolchains=True,use_installed_node=bool(roots),copied_dependency_roots=roots,record_command=True)
        if environment:
            settings.update(gradle_environment=environment,gradle_timeout_seconds=environment["timeout_seconds"])
        stage = "historical_gradle"
        if meter:
            meter.testing()
        history = _phase(out,"history",repo,base,route,settings,roots,environment,{},rooms)
        summary["phase_results"] = {"history": phase_summary(history)}
        if history["status"] == "error":
            detail = history.get("summary") or "没有本轮 JUnit 证据。"
            kind = ("dependency_missing" if re.search(r"(?i)no cached version|no cached|could not resolve|offline mode", detail)
                    else "build_failed")
            return _blocked(out,rooms,summary,stage,kind,detail)
        stage = "rework" if pin["attempt"] > 1 else "checkpoint"
        production = _production(job,pin,frozen,scope,rooms,prior,previous_result)
        sources = {p:v[0].decode() for p,v in production.items()}
        summary["production_sha256"] = identity(sources)
        summary["changed_sources"] = sorted(p for p,v in production.items() if v != frozen["originals"].get(p))
        summary["rework_started"] = (out/"repair-developer.json").is_file()
        save(out/"production.json",sources)
        production_patch = _patch(frozen["originals"],production)
        selected = paths_for_tests(repo,base,frozen["test_roots"],production)
        prior_tests = None
        if prior and previous_result and previous_result.get("status") == "needs_changes":
            old_evidence = _json(prior/"evidence.json")
            if (identity(old_evidence) != previous_result["evidence_id"]
                    or old_evidence["test_plan_sha256"] != sha(_data(prior/"tester.json"))):
                raise WorkflowError("上轮测试交付或证据与终审退回不一致。")
            old_tests = _json(prior/"tester.json")
            prior_tests = {k:old_tests[k] for k in ("files","expected_tests","decision")}
        ids = [r["id"] for r in scope["acceptance"] if r["verification"]=="test"]
        schema = test_delivery_schema(ids)
        schema["properties"].update(fault=obj({"path":STR,"content":STR,"reason":STR}), decision=STR)
        schema["required"].extend(("fault","decision"))
        task = route["task"]

        def validate(answer):
            if answer["gradle_tasks"] != [task]:
                raise WorkflowError("测试计划必须使用程序发现的项目单测任务。")
            try:
                test_edits = edits(answer,frozen["test_roots"],selected,"tester")
                methods, _ = expected_methods(answer,test_edits,selected,{task:route},ids,require_new=False)
            except ValueError as exc:
                raise WorkflowError(str(exc)) from exc
            _reserve(repo,base,set(test_edits)-set(selected))
            enforce(frozen["standards"]["machine_rules"],[*production,*test_edits])
            fault = answer["fault"]
            path = safe_path(fault["path"])
            if (path not in production or not fault["reason"].strip() or not fault["content"].strip()
                    or len(fault["content"].encode()) > 85_000 or "\0" in fault["content"]
                    or fault["content"].encode() == production[path][0]):
                raise WorkflowError("错误对照必须另给一个已接续生产文件的真实错误实现。")
            return test_edits, methods[task], {**production,path:(fault["content"].encode(),False)}

        stage = "tester"
        answer = _call(rooms,"tester",{
            "contract":scope,"source_claims":frozen["contract"].get("source_quote_index", []),
            "task_scope":frozen["plan"]["first_step"], "clarifications":frozen["clarifications"],
            "standards":frozen["standards"],"verified_project_model":route,
            "original_sources":{p:b[0].decode() for p,b in frozen["originals"].items()},
            "actual_patch":production_patch.decode(),"previous_attempt":previous_result,"prior_test_delivery":prior_tests,"existing_tests":{p:b[0].decode() for p,b in selected.items()},
            "historical_tests":history["cases"],
            "role_contract":"独立按原需求和调用方制定局部验收。保留正确的历史断言；可以更新旧断言并新增测试。"
                "同一套测试将在原版、草稿和错误对照上运行。返回完整测试文件、实际任务和用例标识。"
                "另选一个有业务后果且能编译的单点错误，提交该生产文件的完整错误版本；不能通过改测试或构建制造失败。"
                "按现有证据修正上一版需要调整的测试，保留其余可用断言。"
                "在 decision 说明保留、更新、新增断言和未覆盖的调用方。不要运行命令或输出私有配置。"
        },schema,validate)
        test_edits, expected, mutant = validate(answer)
        save(out/"tester.json",answer)
        results = {"history":history}
        for name,files in (("baseline",test_edits),("candidate",{**production,**test_edits}),("control",{**mutant,**test_edits})):
            stage = name
            if meter:
                meter.testing()
            results[name] = _phase(out,name,repo,base,route,settings,roots,environment,files,rooms)
            phase = results[name]
            summary["phase_results"][name] = phase_summary(phase)
            if phase["status"] == "error":
                kind = "build_failed" if name != "control" else "control_build_failed"
                return _blocked(out,rooms,summary,stage,kind,phase.get("summary") or "Gradle 未产出可验收 JUnit。")
        stage = "checks"
        test_gate(**results,expected=expected)
        patch = _patch({**frozen["originals"],**{p:selected[p] for p in test_edits if p in selected}},
                       {**production,**test_edits})
        (out/"change.patch").write_bytes(patch)
        change_id = identity(dict(base_commit=base,pin_id=pin["pin_id"],patch_sha256=sha(patch)))
        evidence = dict(change_id=change_id,test_plan_sha256=sha(_data(out/"tester.json")), scope_sha256=sha(_data(out/"scope.json")),
                        phases=results,toolchain=environment)
        evidence_id = identity(evidence)
        save(out/"evidence.json",evidence)
        stage = "reviewer"
        summary.update(change_id=change_id,evidence_id=evidence_id)
        result = _review(out,rooms,frozen,pin,scope,answer,results,patch,change_id,evidence_id,summary)
        load_draft(job,request,pin,previous)
        save(out/"report.json",result)
        return result
    except ModelCallError as exc:
        return _blocked(out,rooms,summary,stage,"model_call_failed",exc.public_message)
    except (ValueError,OSError,DiscoveryError,ET.ParseError) as exc:
        kind = {"environment":"dependency_missing","tester":"test_code_error","baseline":"build_failed",
                "candidate":"build_failed","control":"control_failed","checks":"test_gate_failed"}.get(stage,"verification_error")
        return _blocked(out,rooms,summary,stage,kind,str(exc))
    finally:
        save(out/"calls.json",rooms.calls)


def phase_summary(result):
    return {k:result.get(k) for k in ("task","status","executed","failures","skipped","summary","artifact_dir","exit_code")}


def _blocked(out,rooms,summary,stage,kind,reason):
    result = {**summary,"status":"blocked","failed_stage":stage,"failure_kind":kind,"reason":reason}
    rooms.check(result)
    save(out/"report.json",result)
    return result


def verify_current(job, request, record):
    pin = record["_android_slice"]
    first = artifacts(job, {"_android_slice":{**pin,"attempt":1}}).parent
    load_draft(job, request, pin, _json(first/"prior-status.json"))
    return verify(artifacts(job,record), record["result"], pin)


def verify(out, report, pin):
    try:
        evidence = _json(out/"evidence.json")
        scope = _json(out/"scope.json")
        review = _json(out/"review.json")
        change = identity(dict(base_commit=pin["base_commit"],pin_id=pin["pin_id"],patch_sha256=sha(_data(out/"change.patch"))))
        candidate = evidence["phases"]["candidate"]
        return (report == _json(out/"report.json") and report["review_passed"] is True
                and report["status"] == PASSED and change == report["change_id"] == evidence["change_id"]
                and identity(evidence) == report["evidence_id"]
                and report["review_sha256"] == sha(_data(out/"review.json"))
                and evidence["test_plan_sha256"] == sha(_data(out/"tester.json"))
                and evidence["scope_sha256"] == sha(_data(out/"scope.json"))
                and report["tests"] == {k:candidate[k] for k in ("executed","failures","skipped")}
                and all(details(out,phase)==phase["failure_details"] and
                        _json(out/safe_path(phase["artifact_dir"])/"gradle.json")==phase
                        for phase in evidence["phases"].values())
                and check_review(review,scope,change,report["evidence_id"]))
    except (ValueError,OSError,KeyError,TypeError,ET.ParseError):
        return False
