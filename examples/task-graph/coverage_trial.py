"""Local cross-module Vitest trial with independent roles, live regression and sealed replay."""
import argparse
from pathlib import Path
import tempfile

import coverage_project as project
import coverage_suites as suites
import module_coverage as coverage
from common import HERE, STR, materialize, obj, read, save
from history_review import review_input, verify_review
from history_update import VERDICT, patch
from history_verify import unique_calls
from rule_contract import CONTRACT, IMPLEMENTATION, require
from rule_resume import role_call
from rule_trial import digest, signature, vitest
from vitest_history import HistoryRunner

DEVELOP = obj(dict(**IMPLEMENTATION["properties"], path=STR))
REVIEW = """独立评审本次生产改动和所有测试改动。根据需求和实际源码，逐项判断跨文件哪些覆盖重复，
哪些有独立价值，应该同步更新、保留或补建的断言是否都做到了。点出具体调用、可能漏掉什么错误。
测量中 group 为交付测试方法，each 为逐行单跑，full 额外包含全域探针。判断交付测试自身有无削弱原保护。
approved 表示能否批准本次整体变更。reason 写判断依据，observed 只写实测，inferred 写代码推断。
code_quote 只逐字摘录一条新增或改后的 expect 断言整行（含分号，无 diff 加号），退回时引用问题行。
原样填写 candidate_id 和 evidence_id。不执行命令，不假定未提供的测试结果。"""


def record(path, value, replay):
    if replay or path.exists():
        require(read(path) == value, f"记录已变化：{path.name}")
    else:
        save(path, value)


def compare(data, out, replay):
    runner = HistoryRunner(data)

    def measure(name, source, suite, keys):
        folder = out/name
        execute = runner.replay if replay or folder.exists() else runner.run
        return execute(folder, source, suite, keys)
    return measure


def expected_failures(plan, rows):
    ids = {d["case"] for d in plan["decisions"] if d["action"] == "update"}
    ids.update(a["id"] for a in plan["additions"])
    return dict(group=suites.groups([row for row in rows if row["id"] in ids]), each=ids)


def regression(measure, phase, code, tests, rows, expected):
    split, keys = suites.separate(tests, rows)
    group = measure(phase+"/group", code, tests, suites.groups(rows))
    each = measure(phase+"/each", code, split, keys)
    require(set(map(tuple, group["failed"])) == expected["group"]
            and {k[-1] for k in each["failed"]} == expected["each"], "实际失败与断言级预期不符。")
    return dict(group=group, each=each)


def analyze(root, data, out, *, replay):
    record(out/"binding.json", data["binding"], replay)
    record(out/"project.json", data["runner"].plan, replay)
    record(out/"inventory.json", dict(rows=data["rows"], routes=data["routes"]), replay)
    measure = compare(data, out, replay)
    original = measure("original", data["code"], data["tests"], suites.groups(data["rows"]))
    require(not original["failed"], "旧项目原测试已失败。")
    contract = role_call(root,data,out/"coordinator","coordinator",data["payloads"]["coordinator"],
                         CONTRACT,replay=replay)
    targets = suites.contract(data, contract)
    tester = role_call(root,data,out/"tester","tester",coverage.proposal(data),coverage.AUDIT,replay=replay)
    unique_calls([out/"coordinator",out/"tester"])
    probes, keys = suites.probes(data, targets)
    before = measure("domain", data["code"], probes, keys)
    data["changed"] = suites.changes(data, targets, before)
    plan = coverage.reconcile(data, targets, tester)
    suites.require_trial_scope(data, targets, plan)
    tests = suites.render(data, plan)
    rows = suites.layout(data, plan, tests)
    decision = dict(plan, outcomes=targets, changed=sorted(data["changed"]), layout=rows,
                    answers=digest([contract, tester]), baseline=digest([original, before]))
    record(out/"decision.json", decision, replay)
    return decision, tests, probes, keys


def develop(root, data, out, decision, tests, *, replay):
    rows = decision["layout"]
    red = regression(compare(data,out,replay), "exact/baseline", data["code"], tests, rows,
                     expected_failures(decision, rows))
    reply = role_call(root,data,out/"developer","developer",data["payloads"]["developer"],DEVELOP,replay=replay)
    path = reply["path"]
    body = reply["source"].encode()
    require(path == data["core"] and reply["reason"].strip() and
            signature(data["runner"],body) == data["signature"], "生产改动必须保留共享函数签名。")
    data["target"] = data["code"] | {path:(body,False)}
    return red


def save_patch(path, content, replay):
    if replay or path.exists():
        require(path.read_text() == content, "受审补丁发生变化。")
    else:
        path.write_text(content)


def check_quotes(decision, exact, control, weak_line):
    changed = expected_failures(decision, decision["layout"])["each"]
    quotes = {r["quote"] for r in decision["layout"] if r["id"] in changed}
    require(exact["code_quote"].strip() in quotes, "精确版评审必须引用更新或补建的完整断言。")
    require(control["code_quote"].strip() == weak_line, "放宽版评审必须引用具体问题断言。")


def assess(root, data, out, decision, tests, probes, keys, red, *, replay):
    rows = decision["layout"]
    weak, weak_id, weak_line = suites.loosen(data, decision, tests, rows)
    measure = compare(data,out,replay)
    save_patch(out/"production.patch", patch(data["code"], data["target"]), replay)
    payloads = {}
    for name, suite in (("exact",tests), ("control",weak)):
        if name == "control":
            red = regression(measure, name+"/baseline", data["code"], suite, rows,
                             expected_failures(decision, rows))
        green = regression(measure, name+"/candidate", data["target"], suite, rows,
                           dict(group=set(), each=set()))
        full = measure(name+"/full", data["target"], suite | probes, suites.groups(rows) | keys)
        require(not full["failed"], "完整回归失败。")
        evidence = dict(baseline=red, candidate=green, full=full)
        record(out/name/"evidence.json",evidence,replay)
        bound = dict(data, binding=dict(data["binding"], decision=digest(decision)))
        payload = review_input(bound, suite, evidence)
        payload["role_contract"] = REVIEW
        save_patch(out/name/"change.patch",payload["diff"],replay)
        payloads[name] = payload
    reviews = {}
    for name,payload in payloads.items():
        reply = role_call(root,data,out/name/"reviewer","reviewer",payload,VERDICT,replay=replay)
        verify_review(reply, payload)
        reviews[name] = reply
    contexts = unique_calls([out/key for key in ("coordinator","tester","developer",
                                                 "exact/reviewer","control/reviewer")])
    check_quotes(decision, reviews["exact"], reviews["control"], weak_line)
    require(reviews["exact"]["approved"] and not reviews["control"]["approved"],
            "独立评审未正确区分两版测试。")
    require(all(reviews["control"][k] != reviews["exact"][k] for k in ("candidate_id","evidence_id")),
            "两份不同的测试必须分别验收。")
    return dict(reviews=reviews, contexts=contexts, weak_id=weak_id)


def run(root, data, out, *, replay):
    from coverage_witnesses import challenge
    decision, tests, probes, keys = analyze(root,data,out,replay=replay)
    red = develop(root,data,out,decision,tests,replay=replay)
    reviewed = assess(root,data,out,decision,tests,probes,keys,red,replay=replay)
    faults = challenge(data,decision,tests,compare(data,out,replay))
    record(out/"witnesses.json", faults, replay)
    exact = reviewed["reviews"]["exact"]
    result = dict(state="verified", candidate_id=exact["candidate_id"], evidence_id=exact["evidence_id"],
                  contexts=reviewed["contexts"], decision=digest(decision), reviews=digest(reviewed),
                  witnesses=digest(faults), updated=len(decision["changes"]), added=len(decision["additions"]),
                  retained=len(decision["decisions"])-len(decision["changes"]), relations=len(faults["pairs"]))
    record(out/"status.json", result, replay)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("--verify", action="store_true", help="核对封存输入与回执，不重新调用岗位或运行 Vitest")
    args = parser.parse_args()
    out = args.out.resolve()
    if out.is_relative_to(HERE):
        parser.error("请使用源码仓库外的独立目录。")
    if not args.verify:
        out.mkdir(mode=0o700)
    with tempfile.TemporaryDirectory(prefix="polyflow-coverage-") as tmp:
        root = Path(tmp).resolve()
        files, plan = project.project()
        materialize(root/"project", files)
        runner = vitest.prepare(root/"dependencies", files, plan)
        data = project.prepare(root, runner, files)
        print(run(root, data, out, replay=args.verify))


if __name__ == "__main__":
    main()
