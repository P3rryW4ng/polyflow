"""Reproduce a review finding against the frozen rejected candidate before development."""
from pathlib import Path
import tempfile

from android_engine import (WorkflowError, edits, expected_methods, git, gradle_phase, observe, owned, sha,
                            test_delivery_schema, texts, write_files)


def first_changes(originals, repair, proots, troots):
    history = repair["first_report"]
    prod, tests = history["changed_production"], history["changed_tests"]
    if (len(set(prod+tests)) != len(prod+tests) or any(not owned(p,proots) for p in prod)
            or any(not owned(p,troots) for p in tests)):
        raise WorkflowError("退回补丁清单超出原工单范围。")
    with tempfile.TemporaryDirectory(prefix="android-rejected-tree-") as temp:
        root = Path(temp).resolve()
        paths = prod+tests
        write_files(root,{p:originals[p] for p in paths if p in originals})
        git(root,"init","-q","--template=")
        git(root,"add","-f","--",".")
        raw = git(root,"apply","--numstat","-z","-",data=repair["patch"],raw=True)
        actual = {line.split(b"\t",2)[2].decode() for line in raw.split(b"\0") if line}
        if actual != set(paths):
            raise WorkflowError("退回补丁范围与报告不符。")
        git(root,"apply","--whitespace=nowarn","-",data=repair["patch"])
        applied = {p:((root/p).read_bytes(),originals.get(p,(None,False))[1]) for p in paths}
    return {p:applied[p] for p in prod}, {p:applied[p] for p in tests}


def cases(result):
    return {(case["class_name"],case["method_name"]) for case in result["cases"]}


def reproduce(broker, originals, proots, troots, direct, config, repair, models, mode, report, seed, out):
    first_prod, first_tests = first_changes(originals,repair,proots,troots)
    prior = {entry["task"]:entry["candidate"] for entry in repair["first_evidence"]["tasks"] if entry["task"] in direct}
    first_cases = {task:cases(evidence) for task,evidence in prior.items()}
    if (len(direct) != 1 or first_cases.keys() != direct.keys()
            or not all(entry["status"] == "passed" for entry in prior.values())):
        raise WorkflowError("普通 Android 评审返工需要一个已完成回归的直接变更模块。")
    existing = {**originals,**first_tests}
    relevant = set(first_tests) | set(repair["plan"].get("model_tests",()))
    if not relevant:
        relevant = {p for p in existing if owned(p,troots)}
    feedback = {"reason":repair["review"]["reason"],"change_id":repair["review"]["change_id"],
                "evidence_id":repair["review"]["evidence_id"]}
    delivery = broker.call("tester",{"existing_tests":texts(existing,sorted(relevant)),
          "owned_roots":troots,"gradle_tasks":list(direct.values()),"rejected_review":feedback,
          "repair_instruction":"只新增一个完整测试文件和一个普通 JUnit 用例，旧测试文件保持原样。"
                               "把退回意见中的额外行为当作待验证推断。用 assertEquals 明确写旧行为的预期和公开 API 的实际值。"
                               "该用例应在原版预期通过，在退回候选上预期失败。只返回该用例的测试身份。"},
          test_delivery_schema(None),models["tester"],mode,report)
    task, = direct
    tests = edits(delivery,troots,existing,"tester")
    if (set(tests) & set(existing) or len(tests) != 1 or delivery["gradle_tasks"] != [task]
            or len(delivery["expected_tests"]) != 1):
        raise WorkflowError("评审反例只允许新增一个独立测试文件和一个已登记用例。")
    requested, added = expected_methods(delivery,tests,existing,direct)
    if not added[task] or added[task] & first_cases[task]:
        raise WorkflowError("评审反例须独立于退回轮次已执行用例。")
    all_tests = {**first_tests,**tests}
    expected = first_cases[task] | added[task]
    observed = {}
    for phase, changes in (("baseline",{}),("rejected",first_prod)):
        with tempfile.TemporaryDirectory(prefix="android-review-reproduction-") as temp:
            root = Path(temp).resolve()
            seed(root)
            result = gradle_phase(root,{**all_tests,**changes},direct[task],config,out,
                                  "reproduction/"+phase,broker)
        observed[phase] = result
        report["reproduction"]=observed
        if cases(result) != expected or result["executed"] != len(expected) or result["skipped"]:
            raise WorkflowError("返工复现未执行退回轮次全部用例和同一个新反例。")
    if not added[task] <= observe(observed["baseline"],"passed") or not added[task] <= observe(observed["rejected"],"failed"):
        raise WorkflowError("原版和退回候选的实测结果未复现这条评审推断。")
    report["repair_test"] = delivery["expected_tests"][0]
    report["stages"]["reproduction"]="observed"
    detail = {"first_review":feedback,"regression":delivery["expected_tests"],
              "results":{phase:next(c for c in result["cases"] if (c["class_name"],c["method_name"]) in added[task])
                         for phase,result in observed.items()},
              "rejected_production":texts(first_prod,sorted(first_prod))}
    return all_tests, requested, expected, detail
