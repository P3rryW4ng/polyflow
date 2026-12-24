"""Run the previously verified Android adapter through the same four role selections."""
import json
from pathlib import Path
import sys
import tempfile
from common import HERE, REVIEW, STR, WorkflowError, array, canonical, git, obj, read, safe_path, save, sha
from workflow import check_review, review_schema, REVIEW_GUIDE, SCOPE_GUIDE
from policy import enforce

ANDROID_MODULES = HERE/"adapters/android"
INSTRUCTIONS = {
    "developer":SCOPE_GUIDE+"落实引文要求的最小变更，保留已有行为。在分配模块内只编辑生产 Java/Kotlin 或 Android layout 资源。files 返回完整文件。",
    "tester":SCOPE_GUIDE+("只为引文支持的行为和受影响的既有行为新增用例。你只负责依据本次投递的 public_context、existing_tests 和合同编写测试，用单个 JSON 回传完整文件。"
              "按已有测试的 JUnit 版本与公开 API 写可在本地 JVM 执行的新用例。每个直接模块至少一项。"
              "Gradle、Git、终端、设备和文件操作由调度程序执行；本岗位直接返回 JSON，无需调用工具。"
              "gradle_tasks 回复完整任务路径字符串列表，expected_tests 每项填写 task、class_name（JVM 全名）、method_name（按 JUnit 显示名填写 Kotlin 方法，省略源码反引号）、对应 verification=test 的 acceptance_ids。每个编号至少覆盖一次。"),
    "reviewer":REVIEW_GUIDE
}


def validate_gradle_profile(repo, profile):
    sys.path.insert(0,str(ANDROID_MODULES))
    try:
        from android_engine import baseline_commit
        from gradle_project import resolve
        return resolve(repo,baseline_commit(repo),profile)
    finally:
        sys.path.remove(str(ANDROID_MODULES))


def run_android_job(repo,base,rooms,contract,standards,out,config,*,before_review=None,scope_request=None,symbols=(),repair=None,run_id=None):
    sys.path.insert(0,str(ANDROID_MODULES))
    try:
        from android_engine import WorkflowError as AndroidError, run_android
        public_review={}
        changed=set()
        def deliver(*,role,model,docs,schema,mode,review_patch=None,production_paths=None):
            delivered={k:v for k,v in docs.items() if k!="private_note"}
            delivered.update(contract=contract,standards=standards,role_contract=INSTRUCTIONS[role])
            if "repair_instruction" in docs:
                delivered["role_contract"] = docs["repair_instruction"]
            if role=="developer" and "decision" in schema["required"]:
                delivered["role_contract"]+=" 在 decision 中简述你选择的实现技术、依据的项目文件和调用关系。"
            if role=="developer" and "read_more" in schema["required"]:
                delivered["role_contract"]+=" 需要补读源码时，按 source_selection 的说明使用 read_more。"
            if role=="reviewer":
                from review_context import review_with_sources
                delivered["requirement_sources"]=read(out/"sources.json")
                verdict=review_schema(contract,docs["change_id"],docs["evidence_id"],docs.get("commit"))
                answer=review_with_sources(rooms,delivered,verdict,repo=repo,base=base,patch=review_patch,
                                           production_paths=production_paths,audit_path=out/"review-context.json")
            else:
                answer=rooms.call(role,delivered,schema)
            if role=="developer":
                # Measure the actual documents sent across the role boundary.
                # Public symbol projections are generated summaries, not file bodies.
                rooms.calls[-1]["file_inputs"] = {
                    kind: {name:len(content.encode("utf-8")) for name,content in values.items()
                           if name!="api_signatures"}
                    for kind,values in (("production",delivered["production_sources"]),
                                        ("public_context",delivered["public_context"]),
                                        ("project_standards",standards["project"]))
                }
            if role in ("developer","tester"):
                changed.update(f["path"] for f in answer["files"])
                enforce(standards["machine_rules"],changed)
            if role=="reviewer":
                accepted=check_review(answer,contract,docs["change_id"],docs["evidence_id"],docs.get("commit"))
                public_review.update(answer)
                answer={k:answer[k] for k in schema["required"]}
                answer["approved"]=accepted
            return answer,rooms.calls[-1]["receipt"]

        def dispatch(**arguments):
            try:
                return deliver(**arguments)
            except WorkflowError as error:
                # The Android engine only publishes diagnostics from its own error type.
                rooms.check(str(error))
                raise AndroidError(str(error)) from None
        def select_scope(options):
            schema = obj({"module":{"type":"string","enum":[option["module"] for option in options]},
                          "evidence_files":array(STR),"reason":STR})
            return rooms.call("coordinator", {"contract":contract,"gradle_module_candidates":options,
                "role_contract":"从本次 Gradle 主构建中的实际候选选一个最直接负责该行为的生产模块。"
                                "优先核对同时匹配需求的实现和独立测试；区分实现归属、调用方和同名错误。"
                                "evidence_files 只填所选模块资料中提供的路径，说明它们如何支持选择。"},schema)
        from android_scope import select
        multiple = {}
        select_scope.layered = lambda catalog: select(repo, rooms, contract, catalog, out/"android"/"scope",
                                                      multiple=multiple)
        settings={key:config[key] for key in ("gradle_version","java_home","sdk_root","gradle_bin","readonly_modules_cache",
                                              "require_red","developer_context_mode","developer_explain") if key in config}
        bound_ids = {item["target_id"] for item in contract["bindings"]}
        bound_paths = [symbol["path"] for symbol in symbols if symbol["id"] in bound_ids]
        behavior_ids = [row["id"] for row in contract["acceptance"] if row.get("verification", "test") == "test"]
        checks = [row["check"] for row in contract["acceptance"]]
        if "android_gradle" in config:
            settings["android_gradle"] = config["android_gradle"]
        settings.update(repository=str(repo),models={r:v["model"] for r,v in rooms.role_map.items() if r!="coordinator"},private_documents={})
        with tempfile.TemporaryDirectory(prefix="workflow-android-config-") as tmp:
            path=Path(tmp)/"config.json";save(path,settings)
            result=run_android(scope_request or checks[0],checks,path,out/"android", test_acceptance_ids=behavior_ids,
                               bound_paths=bound_paths,
                               dispatch=dispatch,review_dispatch=dispatch,before_review=before_review,
                               scope_selector=select_scope,repair=repair,run_id=run_id)
    finally:
        sys.path.remove(str(ANDROID_MODULES))
    if result.get("status")!="passed":
        if public_review:
            save(out / "review.json", public_review)
        failure = {key: result[key] for key in ("status", "failed_stage", "failure_kind", "candidates", "commit","developer_context",
                                                 "parent_commit", "change_id", "evidence_id","model_discovery",
                                                 "gradle_tasks","baseline_probe","gradle_environment","reproduction") if key in result}
        failure.update(reason=result.get("reason", "请查阅 Android 适配器报告。"), android_report="android/report.json")
        if result.get("failed_stage") == "discovery" and result["status"] == "blocked":
            failure.update(multiple)
        rooms.check(failure)
        return failure
    if result["base_commit"] != base or not public_review:
        raise WorkflowError("Android 交付的基线或评审缺失。")
    # Bind the exact bytes crossing this adapter boundary to the accepted review.
    # Verify and apply the same buffer even if an artifact is replaced on disk later.
    patch = (out / "android/change.patch").read_bytes()
    evidence_bytes = (out / "android/gradle-evidence.json").read_bytes()
    evidence = json.loads(evidence_bytes)
    patch_hash = sha(patch)
    change_id = sha(canonical({"base_commit": base, "patch_sha256": patch_hash}))
    evidence_id = sha(canonical(evidence))
    if (result["patch_sha256"] != patch_hash or result["change_id"] != change_id
            or result["evidence_id"] != evidence_id or evidence.get("base_commit") != base
            or evidence.get("change_id") != change_id or evidence.get("checks", {}).get("passed") is not True
            or not check_review(public_review, contract, change_id, evidence_id,result.get("commit"))):
        raise WorkflowError("Android 补丁、Gradle 证据或逐项评审与已通过的版本不符。")
    names = {safe_path(name) for name in result["changed_production"] + result["changed_tests"]}
    with tempfile.TemporaryDirectory(prefix="workflow-android-apply-") as tmp:
        git(repo, "clone", "--local", "--no-checkout", "-q", "--", str(repo), tmp)
        git(tmp, "checkout", "--detach", "-q", base)
        stats = git(tmp, "apply", "--numstat", "-z", "-", data=patch).stdout
        actual = {safe_path(row.split(b"\t", 2)[2].decode()) for row in stats.rstrip(b"\0").split(b"\0") if row}
        if names != actual:
            raise WorkflowError("Android 补丁的实际文件与交付清单不同。")
        git(tmp, "apply", "--whitespace=nowarn", "-", data=patch)
        post = {name: sha((Path(tmp) / name).read_bytes()) for name in names}
    (out / "change.patch").write_bytes(patch)
    (out / "evidence.json").write_bytes(evidence_bytes)
    save(out / "review.json", public_review)
    return dict(status="passed",change_id=result["change_id"],evidence_id=result["evidence_id"],patch_sha256=result["patch_sha256"],
                evidence_passed=True,review_passed=True,changed_sources=result["changed_production"],changed_tests=result["changed_tests"],
                postimages=post,android_report="android/report.json",developer_context=result.get("developer_context",{}),
                **({"gradle_environment":result["gradle_environment"]} if "gradle_environment" in result else {}),
                **({"review_reason":public_review["reason"]} if repair is not None else {}))
