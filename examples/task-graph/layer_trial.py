"""Measure migration through a page, a view model, a service and a repository."""
from pathlib import Path

import coverage_project as project
import coverage_suites as suites
import coverage_trial as trial
import module_coverage as coverage
from common import STR, array, obj, sha, snapshot_digest, WorkflowError
from rule_contract import CONTRACT, choice, indexed, require
from rule_resume import role_call

FIXTURE = Path(__file__).with_name("gallery-layers")
TRACE = obj(dict(source=STR, chain=array(STR), role=choice("presentation","channel","activity","policy","forward"),
                 reason=STR))
SCHEMA = obj(dict(decisions=coverage.AUDIT["properties"]["decisions"],
                  additions=coverage.AUDIT["properties"]["additions"], traces=array(TRACE)))
GUIDE = """独立从原文、旧源码和历史测试找出调用链和影响范围。只交分析，不声称已运行。
每个测试文件写一个 traces，source 填项目相对路径，chain 从被测函数到最终业务函数逐个列函数名（无括号）。
role 按本层自身的生产逻辑选择 presentation 展示、channel 渠道绑定或映射、activity 活动状态转换、
policy 核心业务或 forward 纯传递。reason 请说明参数如何传到下一层、单测能独立定位什么错误、
与上游集成测试有什么重叠。不要把下游逻辑算作本层职责。
逐条在 decisions 写历史决定，case 取 cases 的编号。选 keep 或 update。expected 填该入口的完整目标字符串，
保留项也填写，ref 精确填决定核心文案的原文段落 id，reason 说明本输入的判断依据。
对每个输出发生变化的可达输入，检查各个真实入口的断言。仅在该入口缺少这条变更输入时才填 additions。
未变行为的缺口由单独的临时探针核对。不要重复已有覆盖，不改历史调用和方法，不删除历史断言。
新增项 id 自定且唯一，source 选已经导入本函数的测试文件，when 按本入口真实形参顺序填原值字符串数组，
布尔值用 true 或 false 字符串。title 自定独立用例名称。完整预期和引文要求同上。"""


def proposal(data):
    return dict(data["payload"], cases={r["id"]:r["quote"] for r in data["rows"]}, role_contract=GUIDE)


def roles(root, data, out, replay):
    contract = role_call(root,data,out/"coordinator","coordinator",data["payloads"]["coordinator"],
                         CONTRACT,replay=replay)
    targets = suites.contract(data, contract)
    tester = role_call(root,data,out/"tester","tester",proposal(data),SCHEMA,replay=replay)
    trial.unique_calls([out/"coordinator",out/"tester"])
    return contract, targets, tester


def prepare(root, runner, files):
    import typescript_trace as trace
    code = {p: files[p] for p in runner.plan["production_files"]}
    tests = {p: files[p] for p in runner.plan["test_files"]}
    steps = trace.parse(runner, code)
    routes, chain = trace.resolve(steps)
    core = chain[-1]
    data = project.assemble(root, runner, files, FIXTURE, code, tests, core, steps[core], routes)
    data["binding"].update(forward=sha(trace.FORWARD.read_bytes()), domain=sha(trace.LEAF.read_bytes()))
    data.update(steps=steps, chain=chain)
    return data


def responsibility(step):
    if "args" not in step:
        return "policy"
    if step["prefix"]:
        return "presentation"
    if any("not" in a for a in step["args"]):
        return "activity"
    if any("choose" in a or "literal" in a for a in step["args"]):
        return "channel"
    return "forward"


def check_traces(data, tester):
    traces = indexed(tester["traces"], "source")
    require(traces.keys() == data["endpoints"].keys(), "测试文件与路径没有一一对应。")
    for path, endpoint in data["endpoints"].items():
        item = traces[path]
        expected = [data["steps"][p]["name"] for p in data["routes"][endpoint]["chain"]]
        require(item["chain"] == expected and item["reason"].strip() and
                item["role"] == responsibility(data["steps"][endpoint]), f"{path} 转发路径或保护职责不符。")
    return traces


def analyze(root, data, out, replay):
    for name, value in (("binding", data["binding"]), ("project", data["runner"].plan),
                        ("inventory", dict(rows=data["rows"], routes=data["routes"]))):
        trial.record(out/(name+".json"), value, replay)
    measure = trial.compare(data, out, replay)
    original = measure("original", data["code"], data["tests"], suites.groups(data["rows"]))
    require(not original["failed"], "原有测试失败，不能自动迁移。")
    contract, targets, tester = roles(root, data, out, replay)
    traces = check_traces(data, tester)
    probes, keys = suites.probes(data, targets)
    before = measure("domain", data["code"], probes, keys)
    data["changed"] = suites.changes(data, targets, before)
    suites.require_changed_clauses(data, targets)
    plan, _ = coverage.reconcile_edits(data, targets, tester)
    require(plan["changes"] and plan["additions"] and any(d["action"] == "keep" for d in plan["decisions"]),
            "本例须同时覆盖三种决定。")
    tests = suites.render(data, plan)
    rows = suites.layout(data, plan, tests)
    decision = dict(plan, outcomes=targets, changed=sorted(data["changed"]), layout=rows,
                    traces=traces, answers=trial.digest([contract, tester]), baseline=trial.digest([original, before]))
    trial.record(out/"decision.json", decision, replay)
    return decision, tests, probes, keys


def develop(root, data, out, replay):
    decision, tests, probes, keys = analyze(root, data, out, replay)
    red = trial.develop(root, data, out, decision, tests, replay=replay)
    return decision, tests, probes, keys, red


def variants():
    """Private faults specific to this fixture. Do not supply these to the roles."""
    yield "page", "lib/page.ts", "过期票丢掉页面前缀", "'退票｜' +", "(status === 'expired' ? '' : '退票｜') +"
    yield "view-model", "lib/view-model.ts", "按钮把线上渠道接成窗口", "status, true, running", "status, false, running"
    yield "activity", "lib/service.ts", "服务忘记将进行中取反", "!running", "running"
    yield "fixed-web", "lib/service.ts", "服务把渠道写死为线上", "lookupLabel(online,", "lookupLabel(true,"
    yield "repository", "lib/repository.ts", "仓库把两种渠道映射颠倒", "'web' : 'desk'", "'desk' : 'web'"
    # These two approved texts belong to this synthetic exercise only.
    for channel, text in (("web", "线上复核"), ("desk", "窗口复核")):
        yield channel, "lib/refund.ts", f"共享函数将{text}恢复为旧文案", text, "申请复核"


def challenge(data, decision, tests, measure):
    rows = decision["layout"]
    split, keys = suites.separate(tests, rows)
    result = {}
    for name, path, reason, before, after in variants():
        body = data["target"][path][0].decode()
        require(body.count(before) == 1, f"{name} 无法唯一注入该错误，不能视为检出。")
        code = data["target"] | {path:(body.replace(before, after).encode(), False)}
        evidence = measure("faults/"+name, code, split, keys)
        failed = sorted(key[-1] for key in evidence["failed"])
        affected = {r["endpoint"] for r in rows if r["id"] in failed}
        hits = [ep for ep in data["chain"] if ep in affected]
        reachable = {ep for ep in data["routes"] if path in data["routes"][ep]["chain"]}
        require(path in hits and affected <= reachable, f"{path} 缺少直接检出或波及无关调用。")
        if name == "page":
            weak, changed, _ = suites.loosen(data, decision, tests, rows)
            exact = measure("faults/page-actual", code, tests, suites.groups(rows))
            control = measure("faults/page-control", code, weak, suites.groups(rows))
            require(failed == [changed] and len(exact["failed"]) == 1 and not control["failed"],
                    "未能证明放宽测试漏检页面前缀。")
        result[name] = dict(endpoint=path, reason=reason, failed=failed, hits=hits,
                            snapshot=evidence["snapshot"], report=evidence["vitest_sha256"])
    require({r["endpoint"] for r in result.values()} == set(data["routes"]), "仍有层未受验证。")
    return result


def execute(root, runner, files, out, *, replay=False):
    """Stop before proposing any edit if even one forwarder cannot be resolved."""
    if not replay:
        out.mkdir(exist_ok=True, mode=0o700)
    before = snapshot_digest(files)
    try:
        data = prepare(root, runner, files)
    except WorkflowError as exc:
        if not replay:
            require(not any(out.iterdir()), "已有试验不能用不同来源覆盖。")
        result = dict(state="blocked", stage="trace", source=before, reason=str(exc))
        trial.record(out/"status.json", result, replay)
        require({p.name for p in out.iterdir()} == {"status.json"}, "无法识别路径的反例不应有改动。")
        return result
    result = develop(root, data, out, replay)
    reviews = trial.assess(root, data, out, *result, replay=replay)
    decision, tests = result[:2]
    faults = challenge(data, decision, tests, trial.compare(data, out, replay))
    trial.record(out/"faults.json", faults, replay)
    approved = reviews["reviews"]["exact"]
    status = dict(state="verified", candidate_id=approved["candidate_id"], evidence_id=approved["evidence_id"],
                  contexts=reviews["contexts"], source=before, decision=trial.digest(decision),
                  review=trial.digest(reviews), faults=trial.digest(faults),
                  functions=[data["routes"][file]["name"] for file in data["chain"]],
                  updated=len(decision["changes"]), added=len(decision["additions"]),
                  retained=len(decision["decisions"])-len(decision["changes"]))
    trial.record(out/"status.json", status, replay)
    return status


def negative(root, runner, files, out, *, replay=False):
    service = "lib/service.ts"
    uncertain = files | {service: ((FIXTURE/"ambiguous.txt").read_bytes(), False)}
    snapshot = snapshot_digest(uncertain)
    result = execute(root, runner, uncertain, out, replay=replay)
    require(result["state"] == "blocked" and service in result["reason"]
            and snapshot_digest(uncertain) == snapshot, "动态调用未在修改前正确停止。")
    return result


def main():
    import argparse
    import tempfile
    from common import materialize, HERE
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("--verify", action="store_true")
    args = parser.parse_args()
    base = args.out.resolve()
    if base.is_relative_to(HERE):
        parser.error("请使用维护检出外的独立记录目录。")
    if not args.verify:
        base.mkdir(mode=0o700)
    with tempfile.TemporaryDirectory(prefix="pf-layers-") as tmp:
        root = Path(tmp).resolve()
        files, plan = project.project(FIXTURE)
        materialize(root/"project",files)
        runner = trial.vitest.prepare(root/"dependencies", files, plan)
        print(negative(root, runner, files, base/"dynamic", replay=args.verify))
        print(execute(root, runner, files, base/"trial", replay=args.verify))


if __name__ == "__main__":
    main()
