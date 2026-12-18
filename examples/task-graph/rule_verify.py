"""Run the agreed rules and independently review the historical diff, never the role's plan."""
import posixpath
from pathlib import PurePosixPath

from common import WorkflowError, read, save, snapshot_digest
from history_review import review, verify_review, review_input, test_pair
from history_update import audit_update, replace_lines, VERDICT
from history_verify import unique_calls
from rule_contract import IMPLEMENTATION, require
from rule_gap import append_cases, literal
from rule_trial import decision, digest, sealed, signature
from vitest_history import HistoryRunner

REVIEW_SCOPE = """
这是历史测试专项。逐一依据本次原文、旧代码、生产改动、历史断言及实际差异重新判断。
注意运行报告的统计粒度，不可从一组通过断定每条断言都保持了原保护能力。
code_quote 必须仅引用一条新增断言的完整代码，不含 diff 加号，保留分号和引号，不换行。
如退回，直接引用问题行并具体说明能漏掉什么错误。"""


def generated(path, label, imports, assertions):
    name = str(PurePosixPath(path).with_name(label + ".spec.ts"))
    require(path != name and assertions, "临时套件与原测试冲突或无断言。")
    lines = ["import { expect, it } from 'vitest';", *imports]
    for key, assertion in assertions.items():
        lines.append(f"it({literal(key)}, () => {{ {assertion} }});")
    return {name: (("\n".join(lines)+"\n").encode(), False)}, {(name, "", k) for k in assertions}


def probes(data, verdict):
    path, = data["tests"]
    source, = data["code"]
    api = data["payload"]["signature"]["name"]
    module = posixpath.relpath(source.removesuffix(".ts"), posixpath.dirname(path))
    if not module.startswith("."):
        module = "./" + module
    imports = [f"import {{ {api} }} from {literal(module)};"]
    previous = str(PurePosixPath(path).with_name("original.ts"))
    require(previous not in data["code"], "旧版本不能覆盖受测源码。")
    diff_import = f"import {{ {api} as original }} from './original';"
    checks = {}
    for tag, args in data["inputs"].items():
        params = ", ".join(map(literal, args))
        label = verdict["outcomes"][tag]["expected"]
        rhs = literal(label) if label else f"original({params})"
        checks[tag] = f"expect({api}({params})).toBe({rhs});"
    suite, keys = generated(path, "contract", [*imports, diff_import], checks)
    suite[previous] = data["code"][source]
    return imports, suite, keys


def separated(data, suite, imports):
    path, = suite
    body = suite[path][0].decode().splitlines()
    statements = {f"line-{row['line']}": body[row["line"] - 1].strip() for row in data["rows"]}
    return generated(path, "each", imports, statements)


def measure(data, verdict, folder, execute):
    """Measure the historical groups, individual expects, and all finite inputs independently."""
    suite = data["tests"]
    imports, contract, ids = probes(data, verdict)
    isolated, keys = separated(data, suite, imports)
    groups = set(data["cases"].values())
    return dict(group=execute(folder/"group", data["target"], suite, groups),
                separate=execute(folder/"each", data["target"], isolated, keys),
                domain=execute(folder/"domain", data["target"], contract, ids))


def baseline(data, verdict, folder, execute):
    original = measure(dict(data, target=data["code"]), verdict, folder/"old", execute)
    candidate = measure(data, verdict, folder/"new", execute)
    require(not original["group"]["failed"] and not original["separate"]["failed"],
            "原始历史测试已失败，不能自动迁移。")
    lines = {e["line"] for e in verdict["changes"]}
    expected = {data["cases"][r["title"]] for r in data["rows"] if r["line"] in lines}
    changed = {r["input"] for r in verdict["decisions"] if r["action"] == "update"}
    if "invalidated" in verdict:
        require(set(verdict["invalidated"]) == {f[2] for f in original["domain"]["failed"]},
                "首轮快照不符合新要求的输入与本轮作废范围不一致。")
    require((expected or verdict.get("additions")) and expected == set(map(tuple, candidate["group"]["failed"]))
            and {f"line-{n}" for n in lines} == {f[2] for f in candidate["separate"]["failed"]}
            and changed <= {f[2] for f in original["domain"]["failed"]}
            and not candidate["domain"]["failed"], "实际失败行、输入行为或分组与独立结论不一致。")
    return expected, dict(old=original, new=candidate)


def variants(data, verdict):
    if verdict.get("additions"):
        exact = append_cases(data, verdict)
        row = data["rows"][-1]
        require(len(row["expected"]) > 1, "补建对照需要多字文案。")
        previous = verdict["invalidated"][verdict["additions"][-1]["input"]]["expected"]
        # The weaker test must still fail on the previous version.
        fragment = next((c for c in row["expected"] if c not in previous), row["expected"])
        require(fragment not in previous, "旧版已包含完整目标文案，无法做包含匹配对照。")
    else:
        exact = replace_lines(data["tests"], verdict["changes"])
        kept = {d["case"] for d in verdict["decisions"] if d["action"] == "keep"}
        row = next((r for r in data["rows"] if r["id"] in kept and len(r["expected"]) > 1), None)
        require(row, "没有可供独立对照的保留行。")
        fragment = row["expected"][:1]
    # Generic negative control: weaken one protected exact matcher with a multi-character label.
    weaker = dict(source=row["source"], line=row["line"], before=row["quote"],
                  after=f"expect({row['call']}).toContain({literal(fragment)});")
    return {"exact": exact, "control": replace_lines(exact, [weaker])}, weaker


def acceptance(data, verdict, suites, control, reviews):
    allowed = {}
    for name, suite in suites.items():
        try:
            if verdict.get("additions"):
                require(suite == append_cases(data, verdict), "补建断言或历史行发生未授权变化。")
            else:
                audit_update(data["tests"], suite, verdict["changes"])
            allowed[name] = True
        except WorkflowError:
            allowed[name] = False
    require(allowed == {"exact": True, "control": False}, "程序未独立拦截对照。")
    if verdict.get("additions"):
        require(reviews["exact"]["code_quote"].strip() == control["before"],
                "补建评审必须引用实际新增的精确断言。")
    require(reviews["exact"]["approved"] and not reviews["control"]["approved"]
            and reviews["control"]["code_quote"].strip() == control["after"],
            "独立评审未批准精确版，或未准确指出额外放宽的断言。")
    return allowed


def verify(root, data, out):
    verdict = decision(data, out)
    require(verdict == read(out/"decision.json"), "决策已被替换。")
    if verdict["state"] == "needs_clarification":
        names = {"tester", "coordinator", "decision.json", "status.json", "binding.json", "project.json"}
        present = {p.name for p in out.iterdir()}
        if present == names | {"continuation"}:
            from rule_resume import verify_continuation
            verify_continuation(root, data, out, verdict)
            return
        require(read(out/"status.json") == verdict and present == names,
                "待澄清记录与实际投递范围不符。")
        return
    return verify_delivery(root, data, out, verdict)


def verify_delivery(root, data, out, verdict):
    require(verdict["state"] == "ready" and (verdict["changes"] or verdict.get("additions")),
            "缺少已核实的更新决定。")
    result = sealed(out/"developer", "developer", data["payloads"]["developer"], IMPLEMENTATION)
    body = result["source"].encode()
    require(0 < len(body) <= 16000 and result["reason"].strip() and
            signature(data["runner"], body) == data["payload"]["signature"], "生产函数不符合受测接口。")
    data["target"] = {next(iter(data["code"])): (body, False)}
    data["review_scope"] = REVIEW_SCOPE
    adapter = HistoryRunner(data)
    record = out/"evidence.json"
    fresh = not record.exists()
    execute = adapter.run if fresh else adapter.replay
    data["failed"], facts = baseline(data, verdict, out/"baseline", execute)
    if verdict.get("additions"):
        # Baseline uses only the original history. The delivered suite also includes the new tests.
        require(data.get("augmented"), "补建前置验证不完整。")
        extra = data["augmented"]
        expected = data["failed"] | extra["new_cases"]
        require(set(map(tuple, data["binding"]["before_development"]["failed"])) == expected,
                "开发前和交付时的失败用例集合不一致。")
        data = dict(data, cases=extra["cases"], rows=extra["rows"], failed=expected)
        if verdict["changes"]:
            require("before_development_each" in data["binding"], "混合修改缺少开发前的逐条失败证据。")
            data["review_scope"] += """
请按两轮答复、实际受测源码及差异审核本轮交付。独立说明哪些旧断言应更新、哪些应保持、
是否有需新增的输入，以及实际实现和测试是否精确覆盖。区分开发前逐条结果与测试方法结果。
code_quote 引用新增测试方法中的完整 expect 断言行。不要引用方法标题或闭合行。"""
        else:
            data["review_scope"] += """
本次检查针对新增的回归用例。独立核对全部旧断言是否保留，新断言能否完整约束答复涉及的输入和输出。
核对补建用例单独随历史测试运行的结果。全域检查通过不能代替对新断言保护能力的判断。"""
    suites, weakened = variants(data, verdict)
    data["binding"] = dict(data["binding"], decision_sha256=digest(verdict),
                           production=snapshot_digest(data["target"]), developer_sha256=digest(result))
    imports, probes_suite, extra = probes(data, verdict)
    for name, suite in suites.items():
        folder = out/"validation"/name
        grouped = set(data["cases"].values())
        combined = execute(folder/"combined", data["target"], {**suite, **probes_suite}, grouped | extra)
        require(not combined["failed"], "组合测试未通过。")
        each, keys = separated(data, suite, imports)
        measured = execute(folder/"each", data["target"], each, keys)
        require(not measured["failed"], "拆分复验未通过。")
        facts[name] = dict(combined=combined, separate=measured)
    if fresh:
        save(record, facts)
    require(read(record) == facts, "历史或全输入测试的原始证据不一致。")
    if "question_id" in data["binding"]:
        data["binding"]["validation_sha256"] = digest(facts)

    reviews = {}
    for name, suite in suites.items():
        folder = out/name
        evidence = test_pair(folder, data, suite, execute)
        payload = review_input(data, suite, {**evidence, **facts[name]})
        review_dir = folder/"reviewer"
        if fresh:
            (folder/"change.patch").write_text(payload["diff"])
            review(root, data, review_dir, payload)
        require((folder/"change.patch").read_text() == payload["diff"], "评审差异已被替换。")
        reply = sealed(review_dir, "reviewer", payload, VERDICT)
        verify_review(reply, payload)
        reviews[name] = reply
    allowed = acceptance(data, verdict, suites, weakened, reviews)
    status = dict(state="verified", decision=digest(verdict), evidence=digest(facts),
                  reviews=reviews, allowed=allowed, control=weakened)
    if fresh:
        save(out/"status.json", status)
    require(read(out/"status.json") == status, "复验与已封存裁决不一致。")
    print(out.name, status["state"], allowed)
    return status


def compare(out):
    # Experiment scoring only. Neither inference nor the permission check uses the variant name.
    a, b = out/"A", out/"B"
    # This comparison describes the first pass, even if B has since been answered.
    states = [read(a/"status.json")["state"], read(b/"decision.json")["state"]]
    require(states == ["verified", "needs_clarification"], "未观察到预期的通过与停问对照。")
    folders = [p/role for p in (a,b) for role in ("tester", "coordinator")]
    folders += [a/"developer", a/"exact/reviewer", a/"control/reviewer"]
    for role in ("tester","coordinator"):
        first, second = [read(p/role/"input.json") for p in (a,b)]
        left, right = [x.pop("requirement")[0]["segments"] for x in (first,second)]
        require(first == second and len(left) == len(right)
                and sum(x["text"] != y["text"] for x,y in zip(left,right)) == 1,
                "两次投递在一条需求之外还有其他差异。")
    runs = {p.relative_to(out).as_posix(): read(p/"receipt.json") for p in folders}
    summary = dict(states=states, contexts=unique_calls(folders),
                   tokens=sum(r["usage"]["total"]["total_tokens"] for r in runs.values()),
                   role_ms=sum(r["elapsed_ms"] for r in runs.values()),
                   calls={name: dict(ms=r["elapsed_ms"], tokens=r["usage"]["total"]["total_tokens"])
                          for name, r in runs.items()})
    save(out/"result.json", summary)
    print(summary)
