"""One JVM-only increment on a pinned Android draft. Never a full Android approval."""
from pathlib import Path
import json
import re
import tempfile

from archive_job import _data
from common import (STR, WorkflowError, array, canonical, git, make_patch, materialize, obj,
                    safe_path, save, sha)
from lifecycle import artifacts
from policy import enforce
from provider_common import ModelCallError
from role_notes import rooms_for_job
from workflow import REVIEW_GUIDE, check_review, review_schema

PLAN = obj({"id":STR, "quotes":array(obj({"ref":STR,"quote":STR})),
            "goal":STR, "excludes":STR, "signature":STR, "filename":STR, "blocked":STR})
IMPLEMENT = obj({"source":STR,"decision":STR})
PROBES = obj({"source":STR, "methods":array(STR), "control":STR, "fault":STR})
ATTEMPTS = 2
PACKAGE = re.compile(r"(?m)^package\s+([A-Za-z_][\w]*(?:\.[A-Za-z_][\w]*)*)\s*$",re.ASCII)


def _require(ok, message):
    if not ok:
        raise WorkflowError(message)


def _digest(value):
    return sha(canonical(value))


def _json(path):
    return json.loads(_data(path))


def _package(text):
    match = PACKAGE.search(text)
    _require(match, "离线增量只接受带明确包名的 Kotlin 文件。")
    return match[1]


def _scope(frozen, pin, plan):
    criteria = {r["id"]:r for r in frozen["contract"]["acceptance"]}
    focus = pin.get("focus_id") or plan["id"]
    _require(focus in criteria and focus == plan["id"], "子任务没有对应所选原验收编号。")
    row = criteria[focus]
    _require(plan["quotes"] and all(len(q["quote"].strip()) >= 5 and any(
        e["ref"] == q["ref"] and q["quote"] in e["quote"] for e in row["evidence"])
        for q in plan["quotes"]), "子任务引文必须逐字来自同一条原始验收条件。")
    _require(plan["goal"].strip() and plan["excludes"].strip() and not plan["blocked"].strip(),
             "子任务缺少范围或依赖尚未满足。")
    sig = plan["signature"].strip()
    _require(re.fullmatch(r"(?:(?:public|internal) )?fun [A-Za-z_][^{};=\n]{3,240}\)\s*:\s*[\w.<>?, ]+",sig),
             "请提供一个带明确返回类型的顶层 Kotlin 纯函数签名。")
    filename = plan["filename"]
    _require(re.fullmatch(r"[A-Z][A-Za-z0-9_]{0,79}\.kt",filename),"需要新建简单 Kotlin 文件名。")
    original, = frozen["sources"]
    path = safe_path(str(Path(original).with_name(filename)))
    _require(path.casefold() != original.casefold(), "不能覆盖原草稿。")
    pkg = _package(frozen["sources"][original])
    roots = [p for p in frozen["test_roots"] if "/src/test/" in p and p.endswith(("/java","/kotlin"))]
    _require(roots,"原模块缺少已登记的 JVM 测试根。")
    test = safe_path(roots[0]+"/"+pkg.replace(".","/")+"/"+Path(filename).stem+"Test.kt")
    enforce(frozen["standards"]["machine_rules"],[original,path,test])
    return dict(package=pkg, production_path=path, test_path=test, goal=plan["goal"],
                excludes=plan["excludes"], signature=sig,
                contract={"acceptance":[dict(id=focus,check=plan["goal"],evidence=plan["quotes"],
                                             verification="test")]})


def _reserve(repo, base, paths):
    tracked = git(repo,"ls-tree","-rz","--name-only",base).stdout.split(b"\0")
    for path in paths:
        key = path.casefold()
        _require(not any(existing and (key == existing or key.startswith(existing+"/")
                         or existing.startswith(key+"/")) for existing in
                         (s.decode().casefold() for s in tracked)),
                 "新增位置会覆盖原提交中已有的文件或链接。")


def _call(rooms, role, docs, schema, validate):
    for attempt in range(2):
        answer = rooms.call(role,docs,schema)
        try:
            validate(answer)
            return answer
        except WorkflowError as exc:
            if attempt:
                raise
            docs = {**docs, "format_feedback":str(exc)}


def _choose(rooms, frozen, pin, repo):
    rows = frozen["contract"]["acceptance"]
    focus = pin.get("focus_id")
    context = [row for row in rows if row["id"] in pin["acceptance_ids"]]
    options = [row for row in rows if not focus or row["id"] == focus]
    def validate(answer):
        if answer["blocked"].strip():
            return
        scope = _scope(frozen,pin,answer)
        _reserve(repo,pin["base_commit"],[scope["production_path"],scope["test_path"]])
    selected = _call(rooms, "coordinator", dict(draft=frozen["sources"],prior_constraints=context,
        options=options,focus_id=focus,role_contract=(
        "只拆出一个紧接当前草稿、可独立运行的 Kotlin/JVM 业务纯函数。保留全部原验收及澄清，不重新分析整单。"
        "仅从 options 的一条验收中选取可离线完成的完整业务规则。使用草稿已有类型，宿主环境值由调用者以原始参数传入。"
        "不得依赖 Android、生成类、后端、Gradle、时钟、网络或外部服务。用 goal 写清输入、输出和规则，excludes 写明尚未实现部分。"
        "quotes 是本子任务引用的原始 evidence 中连续原文及对应 ref，不改写。signature 用一个带返回类型的 Kotlin 顶层函数"
        "或扩展函数完整声明（fun ...(...): ...，不含函数体、默认值或注释），filename 为新文件名。"
        "如果缺少决策或没有独立纯函数，请在 blocked 说明并停止，否则 blocked 为空字符串。")),PLAN,validate)
    _require(not selected["blocked"].strip(),"协调者无法安全拆出离线子任务。"+selected["blocked"][:320])
    scope = _scope(frozen,pin,selected)
    # The selected requirement can be outside the old draft's initial scope.
    if selected["id"] not in pin["acceptance_ids"]:
        context.append(next(row for row in rows if row["id"] == selected["id"]))
    return selected, scope, context


def _validate_file(text, scope, *, test=False):
    _require(0 < len(text.encode()) <= 60_000 and "\0" not in text and _package(text)==scope["package"],
             "单文件须在草稿同包、60,000 字节内。")
    if test:
        _require("@Test" in text or "@org.junit.Test" in text,"须交付独立 JUnit4 测试。")
    else:
        _require("".join(scope["signature"].split()) in "".join(text.split()),"函数声明必须与已确定签名完全一致。")


def _develop(rooms, shared, feedback):
    def validate(value):
        _validate_file(value["source"],shared["task"])
        _require(value["decision"].strip(),"缺少实现与影响说明。")
    return _call(rooms,"developer",{**shared,**feedback,"role_contract":(
        "仅实现 task.goal 的纯 Kotlin/JVM 增量，保留整个 draft。source 返回 task.production_path 的完整新文件，"
        "使用指定包名，精确实现 task.signature，不复制草稿定义。不要新增调用方、测试、配置、I/O 或 Android 依赖。"
        "遵守原验收引文和共享质量要求，说明分支选择、未接入范围和维护成本。")},IMPLEMENT,validate)


def _test_design(rooms, shared, feedback):
    def validate(value):
        _validate_file(value["source"],shared["task"],test=True)
        _validate_file(value["control"],shared["task"])
        names=value["methods"]
        _require(names and len(set(names))==len(names) and all(x.strip() for x in names) and value["fault"].strip(),
                 "测试方法需独立、无重复，并说明错误对照模拟的缺陷。")
    return _call(rooms,"tester",{**shared,**feedback,"role_contract":(
        "独立依据 task 原文、公开函数声明和既有草稿设计黑盒测试。你没有候选实现。source 只写一个同包完整 Kotlin "
        "JUnit4 测试文件，以测试文件名作顶层测试类名。只可用 org.junit.Test / org.junit.Assert 和 JVM 标准库。"
        "使用常规无参 @Test 方法，methods 逐一列出方法名，不含括号。逐一检查不同分支与兼容边界，使用能区分预期的样本，"
        "不能以实现复算期望。control 另给同包、同签名的可编译独立错误测试替身，模拟一个常见的真实规则误解，"
        "不用异常、硬编码测试数据或主动失败。fault 说明误解。替身仅用于反例，不会进入交付补丁。无工具、网络、文件操作。"
        "不修改任何生产文件或先前草稿。")}, PROBES,validate)


def _checks(result, names, *, control=False):
    if result["status"] in {"blocked", "compile_failed"}:
        target = "错误对照" if control else "候选"
        stage = result.get("stage", "setup")
        reason = " ".join(result.get("reason", "离线检查无法完成。").split())
        raise WorkflowError(f"{target}在 {stage} 阶段受阻，{reason[:480]}")
    rows = result["cases"]
    failed = [r for r in rows if r["status"]=="failed"]
    _require(result["status"]==("test_failed" if control else "passed") and names
             and sorted(r["method_name"] for r in rows)==sorted(names)
             and len(rows)==result["executed"]==result["failed"]+result["passed"]
             and result["skipped"]==0 and result["failed"]==len(failed)
             and all(r["status"] in ("passed","failed") for r in rows),
             "实际执行与测试清单不一致，存在跳过项或未达到预期结论。")
    if control:
        _require(failed and all(r["failure_type"] in ("java.lang.AssertionError","org.junit.ComparisonFailure",
                 "junit.framework.ComparisonFailure","org.junit.internal.ArrayComparisonFailure") for r in failed),
                 "错误对照必须触发业务断言，不能用编译或环境错误代替。")
    else:
        _require(not failed,"候选用例未通过。")


def _patch(sources):
    files={name:(content.encode(),False) for name,content in sources.items()}
    with tempfile.TemporaryDirectory(prefix="polyflow-jvm-slice-") as tmp:
        patch=make_patch(Path(tmp)/"patch",{},files)
        root=Path(tmp)/"check"
        materialize(root,{})
        git(root,"apply","--check","-",data=patch)
    return patch


def _binding(pin, scope, production, tests, patch):
    return dict(base_commit=pin["base_commit"],pin_id=pin["pin_id"],draft_sha256=pin["draft_sha256"],
                scope=scope,production_sha256=_digest(production),tests_sha256=_digest(tests),patch_sha256=sha(patch))


def _receipt(scope, pin, attempt, change_id, evidence_id, tests, review):
    return dict(profile="android",status="slice_passed",scope=scope["goal"],module=pin["module"],
                base_commit=pin["base_commit"],pin_id=pin["pin_id"],focus_id=scope["contract"]["acceptance"][0]["id"],
                iteration=attempt,change_id=change_id,evidence_id=evidence_id,
                tests={k:tests[k] for k in ("executed","passed","failed","skipped")},
                review_passed=True,review_sha256=_digest(review),reason=review["reason"])


def _execute(rooms, frozen, pin, out, scope, shared):
    from android_kotlin_runner import run
    dev_feedback, test_feedback = {}, {}
    implementation = probes = None
    for n in range(1,ATTEMPTS+1):
        folder = out/f"round-{n}"
        folder.mkdir()
        if n>1:
            rooms.review_rework = True
        if not implementation:
            implementation = _develop(rooms, shared, dev_feedback)
        save(folder/"developer.json",implementation)
        if not probes:
            probes = _test_design(rooms, shared, test_feedback)
        save(folder/"tester.json",probes)
        _require(probes["control"] != implementation["source"],"错误对照与候选相同。")
        tests={scope["test_path"]:probes["source"]}
        path=scope["production_path"]
        production={**frozen["sources"],path:implementation["source"]}
        control={**frozen["sources"],path:probes["control"]}
        patch=_patch({**production,**tests})
        (folder/"slice.patch").write_bytes(patch)
        binding=_binding(pin,scope,production,tests,patch)
        change_id=_digest(binding)
        negative=run(dict(control),dict(tests),folder/"control")
        if negative["status"] in ("compile_failed","passed") and n<ATTEMPTS:
            probes=None
            test_feedback={"previous_test":_json(folder/"tester.json"),"control_result":negative}
            continue
        _checks(negative,probes["methods"],control=True)
        positive=run(dict(production),dict(tests),folder/"candidate")
        if positive["status"] in ("compile_failed","test_failed") and n<ATTEMPTS:
            dev_feedback={"previous_source":implementation["source"], "failure":positive}
            implementation=None
            continue
        _checks(positive,probes["methods"])
        _verify_execution(folder/"candidate",positive,production,tests)
        _verify_execution(folder/"control",negative,control,tests)
        _require(positive["toolchain"]==negative["toolchain"],"隔离对照的工具链不一致。")
        evidence=dict(change_id=change_id,control_sha256=_digest(control),fault=probes["fault"],
                      methods=probes["methods"],control=negative,candidate=positive)
        save(folder/"binding.json",binding)
        save(folder/"evidence.json",evidence)
        evidence_id=_digest(evidence)
        review=rooms.call("reviewer", {**shared, "actual_patch":patch.decode(),
            "decision":implementation["decision"],"control_test_double":probes["control"],
            "change_id":change_id,"evidence_id":evidence_id,"test_evidence":evidence,
            "role_contract":REVIEW_GUIDE+(
                "本轮只对 task.goal 的离线纯函数和测试独立裁决。引用大条款的其他行为见 excludes，不得宣称整条验收完成。"
                "核对补丁内真实源码、断言和两份 JUnit 回执。control 为隔离错误替身，不是原版或交付文件。"
                "确认错误对照由业务断言识别，候选与对照使用相同测试。核对实际不变量、维护成本和测试缺口。"
                "检查编号只使用 contract.acceptance 的子任务来源编号，不得批准整单、接入、后端或 UI。")},
            review_schema(scope["contract"],change_id,evidence_id))
        save(folder/"review.json",review)
        if check_review(review,scope["contract"],change_id,evidence_id):
            return _receipt(scope,pin,n,change_id,evidence_id,positive,review)
        if review["test_brief"]:
            test_feedback=dict(previous_test=probes,review_requests=review["test_brief"])
            probes=None
        else:
            dev_feedback=dict(previous_source=implementation["source"],review_reason=review["reason"])
            implementation=None
    return dict(profile="android",status="needs_changes",module=pin["module"],scope=scope["goal"],
                base_commit=pin["base_commit"],review_passed=False,reason=review["reason"])



def _pinned(job, request, pin):
    from android_draft_pin import load_draft
    root = job/"android-slices"/pin["pin_id"]
    return load_draft(job,request,pin,_json(root/"prior-status.json"))


def _verify_execution(directory, run, sources, tests):
    from android_kotlin_runner import _cases
    _require(run["sources_sha256"]==_digest(sources) and run["tests_sha256"]==_digest(tests),
             "编译输入与本轮源码、测试文件不一致。")
    for kind in ("production","tests"):
        _require(_json(directory/(kind+".json"))["exit_code"]==0, "未完成独立编译。")
    raw=_json(directory/"junit.json")
    _require(run["cases"]==_cases(raw["exit_code"],raw["output"]), "JUnit 实测回执不一致。")


def _verify_round(out, report, pin, frozen):
    n = report["iteration"]
    _require(type(n) is int and 1 <= n <= ATTEMPTS,"子任务轮次无效。")
    folder = out/f"round-{n}"
    plan = _json(out/"plan.json")
    scope = _scope(frozen,pin,plan)
    dev = _json(folder/"developer.json")
    probes = _json(folder/"tester.json")
    path = scope["production_path"]
    production = {**frozen["sources"],path:dev["source"]}
    tests = {scope["test_path"]:probes["source"]}
    wrong = {**frozen["sources"],path:probes["control"]}
    patch = _data(folder/"slice.patch")
    binding = _binding(pin,scope,production,tests,patch)
    change_id = _digest(binding)
    _require(binding == _json(folder/"binding.json"),"候选快照已变化。")
    candidate = _json(folder/"candidate"/"result.json")
    negative = _json(folder/"control"/"result.json")
    _checks(negative,probes["methods"],control=True)
    _checks(candidate,probes["methods"])
    _verify_execution(folder/"candidate", candidate, production, tests)
    _verify_execution(folder/"control", negative, wrong, tests)
    _require(candidate["toolchain"]==negative["toolchain"],"隔离对照的工具链不一致。")
    evidence = dict(change_id=change_id,control_sha256=_digest(wrong),fault=probes["fault"],
                    methods=probes["methods"],control=negative,candidate=candidate)
    _require(evidence==_json(folder/"evidence.json"),"测试回执已变化。")
    review = _json(folder/"review.json")
    evidence_id = _digest(evidence)
    _require(check_review(review,scope["contract"],change_id,evidence_id),"缺少同一版本的终审批准。")
    expected = _receipt(scope,pin,n,change_id,evidence_id,candidate,review)
    _require(expected == report,"子任务回执与受测内容不一致。")


def verify(out, report):
    """A stale draft, test file, saved result or approval invalidates only this subtask."""
    try:
        root = out.parent if out.parent.parent.name=="android-slices" else out.parent.parent
        job = root.parent.parent
        record = _json(job/"status.json")
        pin = record["_android_slice"]
        if (record["state"]!="finished" or record["result"]!=report or
                artifacts(job,record)!=out or _json(out/"report.json")!=report or _json(out/"pin.json")!=pin):
            return False
        frozen = _pinned(job,_json(job/"request.json"),pin)
        _verify_round(out,report,pin,frozen)
        return True
    except (ValueError, OSError, TypeError, KeyError, IndexError, AttributeError):
        return False


def resume(job, request, pin, meter):
    """The caller owns this job's execution lock. No checkout or Gradle invocation."""
    out = artifacts(job,{"_android_slice":pin})
    save(out/"pin.json",pin)
    repo = Path(request["config"]["workspace"])
    rooms = rooms_for_job(repo, request["config"],meter=meter)
    stage = "checkpoint"
    try:
        frozen = _pinned(job,request,pin)
        stage = "coordinator"
        plan, scope, context = _choose(rooms,frozen,pin,repo)
        save(out/"plan.json",plan)
        shared = dict(task=scope, contract=scope["contract"], draft=frozen["sources"],
                      standards=frozen["standards"], prior_constraints=context)
        stage = "checks"
        result = _execute(rooms,frozen,pin,out,scope,shared)
        if result["status"]=="slice_passed":
            stage = "verify_version"
            _verify_round(out,result,pin,_pinned(job,request,pin))
    except (WorkflowError,ModelCallError) as exc:
        rooms.check(str(exc))
        result = dict(status="blocked", profile="android", module=pin["module"],
                      failed_stage=rooms.calls[-1]["role"] if isinstance(exc,ModelCallError) and rooms.calls else stage,
                      reason=str(exc)[:700],review_passed=False)
    finally:
        save(out/"calls.json",rooms.calls)
    save(out/"report.json",result)
    return result
