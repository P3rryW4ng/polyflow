"""Compare compact rules with a separately derived contract over a finite input domain."""
from itertools import product
import json
from math import prod
import re

from common import STR, WorkflowError, array, obj
from providers import check_shape


def choice(*items):
    return {"type": "string", "enum": list(items)}


_STATE = dict(state=choice("ready", "needs_clarification"), question=STR, question_ref=STR)
_EFFECT = dict(ref=STR, expected=STR, reason=STR)
TESTER = obj(dict(**_STATE,
    rules=array(obj(dict(id=STR, when=array(STR), **_EFFECT))),
    decisions=array(obj(dict(case=STR, action=choice("keep", "update"), rule=STR, reason=STR)))))
CONTRACT = obj(dict(**_STATE, outcomes=array(obj(dict(input=STR, **_EFFECT)))))
IMPLEMENTATION = obj(dict(source=STR, reason=STR))

COMMON = """从当前需求原文判断新版要求。旧代码和历史断言仅证明旧行为，不能补充新的业务决定。
若有任一输入的关键要求无法确定，返回 needs_clarification，question 用一句话向用户具体提问，
question_ref 填歧义所在的一个原文段落 id，所有输出数组留空。不要替用户作决定。
否则返回 ready，question 和 question_ref 均为空字符串。每个 expected 填原文明确给出的完整按钮文案，
不含外层引号；只有原文明示沿用旧行为且未列具体文案时，expected 填空字符串。
ref 逐字填决定该输出的一条原文段落 id。写清理由。只分析本次材料，不运行程序。"""
INFER = COMMON + """
请归纳互斥且覆盖整个参数空间的共同规则 rules，含没有历史断言的组合。每条规则有独立 id。
when 字符串数组按形参顺序每项填一个枚举原值、true 或 false 字符串，或 * 代表任意值。不要按优先级覆盖。
对每个 cases 中的断言独立作出一次 decisions，case 填原编号，rule 填命中的规则 id，说明为何保持或更新。
仅当该输入的精确预期需要改变时选 update。本轮只交分析决定，程序负责按原格式生成断言。"""
DERIVE = COMMON + """
根据本次原文和函数签名，独立为 inputs 中每一个输入给出验收条件，input 填原编号。不要漏掉任何组合。"""
DEVELOP = """请独立落实需求，将唯一的生产文件完整内容放入 source。保留具名导出的函数、参数和类型。
只允许函数内使用 if、else、return、花括号、形参、字面量、严格相等或不等、逻辑运算、括号和三元表达式。
禁止其他声明、调用和注释外的额外内容。不要编写测试或声称已经执行。"""


def require(condition, message):
    if not condition:
        raise WorkflowError(message)


def points(signature):
    groups = [p["values"] for p in signature["parameters"]]
    require(groups and 0 < prod(map(len, groups)) <= 64, "输入域为空或超过 64 组。")
    return {f"i{n}": list(values) for n, values in enumerate(product(*groups), 1)}


def indexed(rows, key):
    result = {r[key]: r for r in rows}
    require(len(result) == len(rows) and all(k.strip() for k in result), "重复或空编号。")
    return result


def effect(item, segments):
    ref, expected = item["ref"], item["expected"]
    require(ref in segments and item["reason"].strip(), "缺少原文或分析依据。")
    text = segments[ref]
    quotes = re.findall("「([^「」]+)」", text)
    clause = re.sub("「[^「」]+」", "", text)
    require(not re.search(r"[「」?？]|是否|待定|尚未确定|禁止|不得|"
                          r"(?:不[再要能应可必准得]?|未|勿|无需|别|取消)\s*(?:沿用|保留|保持|维持|显示|改为)", clause),
            "疑问、否定或待定的表述不能作为目标输出依据。")
    if expected:
        require(expected.strip() and quotes == [expected] and re.search("显示|改为", clause),
                "目标文案必须由该段唯一引文直接支持。")
    else:
        require(not quotes and re.search("沿用|保持不变|保留原|维持原", text),
                "沿用旧行为须有明确的原文授权。")
    return ref, expected


def covered(inputs, when):
    """Return the entire extent of a predicate, including inputs outside a requested slice."""
    hits = set()
    for tag, args in inputs.items():
        values = [str(value).lower() if type(value) is bool else value for value in args]
        require(len(when) == len(values), "规则的输入维数错误。")
        if all(w in ("*", v) for w, v in zip(when, values)):
            hits.add(tag)
    require(hits, "存在未命中任何输入的规则。")
    return hits


def resolve(segments, inputs, rows, tester, contract, *, authorize=True):
    """Neither role can authorize a change on its own. A question wins over a guess."""
    pending = []
    for schema, answer in ((TESTER, tester), (CONTRACT, contract)):
        require(check_shape(schema, answer), "规则交付结构不完整。")
        if answer["state"] == "needs_clarification":
            require(answer["question"].strip() and answer["question_ref"] in segments and
                    not any(answer[k] for k in answer.keys() - _STATE.keys()),
                    "待澄清时不得提交执行计划，且须附原文问题。")
            pending.append(answer)
        else:
            require(not answer["question"] and not answer["question_ref"], "仍有未决问题。")
    if pending:
        question = pending[-1]
        return dict(state="needs_clarification", question=question["question"], ref=question["question_ref"])

    rules = indexed(tester["rules"], "id")
    matched = {}
    for key, rule in rules.items():
        target = effect(rule, segments)
        for tag in sorted(covered(inputs, rule["when"])):
            require(tag not in matched, "同一输入被多条规则覆盖。")
            matched[tag] = (key, *target)
    outcomes = indexed(contract["outcomes"], "input")
    require(matched.keys() == inputs.keys() == outcomes.keys(), "存在未核对的参数组合。")
    for tag, outcome in outcomes.items():
        require(effect(outcome, segments) == matched[tag][1:], f"{tag} 的规则与独立验收依据不一致。")

    decisions = indexed(tester["decisions"], "case")
    require(decisions.keys() == indexed(rows, "id").keys(), "未逐条审查历史断言。")
    by_input = {tuple(args): tag for tag, args in inputs.items()}
    details = []
    for row in rows:
        tag = by_input.get(tuple(row["args"]))
        require(tag is not None, "历史断言超出声明的输入域。")
        key, ref, label = matched[tag]
        item = decisions[row["id"]]
        action = "update" if label and label != row["expected"] else "keep"
        require(item["rule"] == key and item["action"] == action and item["reason"].strip(),
                "历史断言与独立验收结论不符。")
        details.append(dict(case=row["id"], input=tag, ref=ref, action=action,
                            before=row["expected"], after=label or row["expected"]))
    result = dict(decisions=details, outcomes={tag: dict(ref=ref, expected=label)
                                              for tag, (_,ref,label) in matched.items()})
    if authorize:
        result.update(state="ready", changes=edits_for(rows, details))
    return result


def edits_for(rows, details):
    changes = []
    for row, detail in zip(rows, details, strict=True):
        require(row["id"] == detail["case"] and row["expected"] == detail["before"], "历史行与决策不一致。")
        if detail["action"] == "update":
            # Only literals from the requirement may enter the matcher. Reuse the original call.
            literal = json.dumps(detail["after"], ensure_ascii=False)
            changes.append(dict(source=row["source"], line=row["line"], before=row["quote"],
                                after=f"expect({row['call']}).toBe({literal});"))
    return changes
