"""Recover a partial contract without the answer, then resolve only its open inputs."""
from common import STR, array, obj
from rule_contract import (COMMON, CONTRACT, TESTER, choice, covered,
                           edits_for, effect, indexed, require, resolve)


def fields(schema, *keys):
    return {k: schema["properties"][k] for k in keys}


PARTIAL = {
    "tester": obj(dict(**fields(TESTER, "rules", "decisions"), pending=array(array(STR)))),
    "coordinator": obj(dict(**fields(CONTRACT, "outcomes"), pending=array(STR))),
}
SCOPE = obj(dict(state=choice("resolved", "conflict", "unclear"), reason=STR,
                 scope=array(array(STR)), conflicts=array(STR), **fields(CONTRACT, "outcomes")))
ANSWER = "answer-1"

RECOVER = """本轮只整理暂停时可以确定的部分。不要回答 open_question，不能用旧行为替代缺少的决定。
把 open_ref 尚不能确定的输入列入 pending，不给这些输入填写规则、预期或历史断言决定。
对其余输入，expected 填原文明确指定的完整文案（不含引号）。只有原文明示沿用旧行为且未列具体文案时填空字符串。
ref 逐字填唯一的对应原文段落 id，写清理由。只分析本次材料，不运行程序。"""
MASK = """每个条件是按形参顺序排列的字符串数组，每项为枚举原值、true 或 false 字符串，或 * 表示任意值。"""
GUIDES = {
    "tester": RECOVER + MASK + """
pending 填待答的条件数组列表。为其余部分归纳规则 rules，when 按上述格式表达，id 使用 K 开头的独立编号。
所有条件互斥，覆盖整个参数域。对已明确的历史断言逐行填 decisions，case 填原编号，rule 填命中规则 id，
只在该输入的精确预期改变时选 update。待答条件命中的历史断言不填写。""",
    "coordinator": RECOVER + """
pending 仅填待答输入的编号。对其余每个 inputs 中的输入填一条 outcomes，input 填原编号。""",
}
CHECK = """核对用户答复。原文中已经明确的决定不可被这次答复改动。""" + MASK + """
scope 只按答复本身的完整适用范围填写条件列表，不要把答复裁剪成待答范围。
若答复试图改变已有规则，state 填 conflict，conflicts 填冲突的原文段落 id 列表，outcomes 留空。
范围不清或未全面回答时填 unclear，outcomes 留空。仅完整解决所问且没有冲突时填 resolved，
conflicts 留空，逐一给出 inputs 中的待答输入的目标，input 填原编号，ref 填 answer-1，
expected 填用户的精确文案，不含外层引号。写清依据。不重新推导已明确输入的预期。"""
UPDATE = COMMON + """
仅就问题涉及的 inputs 归纳规则 rules 并检查 cases 中的历史断言。答复为 answer-1，ref 填 answer-1。
规则 id 用 D 开头，when 为条件，必须准确限定范围。用完整签名表达条件。""" + MASK + """
逐条填写 decisions，case 填原编号，rule 填命中的规则 id，精确预期改变时选 update。"""


def recovery_payloads(data, question):
    return {role: dict(data["payloads"][role], role_contract=guide,
                       open_question=question["question"], open_ref=question["ref"])
            for role, guide in GUIDES.items()}


def subset(inputs, rows, ids):
    selected = {tag: args for tag, args in inputs.items() if tag in ids}
    args = {tuple(a) for a in selected.values()}
    return selected, [row for row in rows if tuple(row["args"]) in args]


def extent(inputs, masks):
    hits = set()
    for mask in masks:
        group = covered(inputs, mask)
        require(not hits.intersection(group), "同一范围出现多次。")
        hits.update(group)
    return hits


def ready(**kwargs):
    return dict(state="ready", question="", question_ref="", **kwargs)


def freeze(data, question, tester, coordinator):
    inputs, rows = data["inputs"], data["rows"]
    pending = extent(inputs, tester["pending"])
    require(0 < len(pending) < len(inputs) and len(pending) == len(coordinator["pending"])
            and pending == set(coordinator["pending"]), "两岗对待答范围没有形成一致结论。")
    known = inputs.keys() - pending
    require(extent(inputs, [r["when"] for r in tester["rules"]]) == known,
            "已明确条件覆盖了待答输入，或存在遗漏。")
    selected, kept = subset(inputs, rows, known)
    require(len(subset(inputs, rows, pending)[1]) + len(kept) == len(rows), "历史输入不在函数声明内。")
    sources = {k:v for k,v in data["segments"].items() if k != question["ref"]}
    fixed = resolve(sources, selected, kept,
                    ready(rules=tester["rules"], decisions=tester["decisions"]),
                    ready(outcomes=coordinator["outcomes"]), authorize=False)
    return dict(question_id=question["question_id"], pending=sorted(pending), fixed=fixed)


def delta_payloads(data, question, frozen, answer):
    selected, rows = subset(data["inputs"], data["rows"], frozen["pending"])
    original = data["payload"]
    common = dict(signature=original["signature"], inputs=selected, question=question["question"],
                  question_ref=question["ref"], answer={"id": ANSWER, "text": answer})
    return dict(
        coordinator=dict(common, requirement=original["requirement"], role_contract=CHECK),
        tester=dict(common, requirement={question["ref"]: data["segments"][question["ref"]]},
                    cases={r["id"]: r["quote"] for r in rows}, role_contract=UPDATE))


def conflict(data, frozen, answer, coordinator):
    """Check the full claimed scope *before* considering the two roles' proposed outcomes."""
    require(coordinator["reason"].strip() and set(coordinator["conflicts"]) <= data["segments"].keys(),
            "答复核对缺少真实的原文依据。")
    scope = extent(data["inputs"], coordinator["scope"])
    extra = scope - set(frozen["pending"])
    protected = frozen["fixed"]["outcomes"]
    if coordinator["state"] != "resolved" or coordinator["conflicts"] or scope != set(frozen["pending"]):
        return dict(state="rejected", reason=coordinator["reason"], extra=sorted(extra),
                    conflicts=sorted(set(coordinator["conflicts"]) | {protected[k]["ref"] for k in extra}))
    outcomes = indexed(coordinator["outcomes"], "input")
    require(outcomes.keys() == scope, "答复未覆盖待答范围。")
    for item in outcomes.values():
        require(item["expected"], "答复没有提供确定文案。")
        effect(item, {ANSWER: answer})
    return None


def merge(data, frozen, answer, tester, coordinator):
    require(not conflict(data, frozen, answer, coordinator), "答复试图覆盖已明确要求或未解决问题。")
    selected, rows = subset(data["inputs"], data["rows"], frozen["pending"])
    require(tester["state"] == "ready" and
            extent(data["inputs"], [rule["when"] for rule in tester["rules"]]) == selected.keys(),
            "测试岗仍需提问或修改范围越界。")
    delta = resolve({ANSWER: answer}, selected, rows, tester,
                    ready(outcomes=coordinator["outcomes"]), authorize=False)
    fixed = frozen["fixed"]
    outcomes = {**fixed["outcomes"], **delta["outcomes"]}
    all_rows = indexed(fixed["decisions"]+delta["decisions"], "case")
    require(outcomes.keys() == data["inputs"].keys() and
            all_rows.keys() == indexed(data["rows"], "id").keys(), "合并后存在遗漏。")
    details = [all_rows[r["id"]] for r in data["rows"]]
    return dict(state="ready", changes=edits_for(data["rows"], details), decisions=details,
                outcomes=outcomes, recalculated=sorted(selected), reused=sorted(fixed["outcomes"]))
