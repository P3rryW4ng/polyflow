"""Per-clause attribution for a revision replacing one prior decision with distinct outcomes."""
import re

from common import STR, array, obj
from rule_contract import COMMON, choice, covered, effect, indexed, require
from rule_delta import ANSWER, MASK, ready

TARGETS = obj(dict(state=choice("replace", "conflict", "unclear"), reason=STR, supersedes=array(STR),
                   targets=array(obj(dict(when=array(STR), ref=STR, expected=STR, reason=STR)))))
SPLIT = """核对修订意向、原需求及两次答复。仅在新答复明确授权替代相关原文和旧答复，且每种情形均有确定文案、
其余规则不变时，state 填 replace。否则填 conflict 或 unclear。supersedes 只列被替代的旧来源 id。
每个独立变更填一条 targets。when 表示真实适用条件，不裁剪范围。ref 填 answer.segments 中明确给出
对应文案的行 id，expected 只填该行引号内完整文案。不要重列未变更的规则。""" + MASK
INVENTORY = COMMON + """
独立找出第二次答复改变的条件，每种变更各给一条 rules，id 自定且互异，when 表示完整条件，ref 填
answer.segments 中直接提供文案的行 id。不得把旧行为当作新要求。
逐条审阅 cases，每个旧断言必须在 decisions 出现一次。case 填原编号，reason 具体说明依据。
预期有变化选 update，rule 填命中的新规则 id。其他选 keep，rule 填决定保留的原文段落 id 或第一次答复 id。
若变更输入未被历史断言覆盖，在 additions 填精确参数 when、对应新规则 id、独立测试标题 title 和缺口理由 reason。
已有覆盖不重复补建，不生成源码。""" + MASK


def clauses(answer):
    return {f"answer-2#L{i}": line for i, line in enumerate(answer.splitlines(), 1) if line.strip()}


def targets(inputs, prior, answer, plan, ref):
    sources = clauses(answer)
    require(plan["state"] == "replace" and plan["reason"].strip()
            and sorted(plan["supersedes"]) == sorted([ref, ANSWER]),
            "未确认替代两处旧来源。" + plan["reason"])
    old = prior["outcomes"]
    require(old.keys() == inputs.keys(), "首轮输入集合不符。")
    eligible = {tag for tag, item in old.items() if item["ref"] == ANSWER}
    values = {v for tag in eligible for v in inputs[tag] if isinstance(v, str)}
    direct = {key for key, line in sources.items() if "「" in line or "」" in line}
    require(len(direct) == 2 and indexed(plan["targets"], "ref").keys() == direct,
            "每条文案须独占一行，并且与变更逐条对应。")
    mapped = {}
    for target in plan["targets"]:
        source, label = effect(target, sources)
        tags = covered(inputs, target["when"])
        require(len(tags) == 1 and tags <= eligible and not tags.intersection(mapped),
                "多条修订条件重叠、越界或不精确。")
        tag, = tags
        # Check explicit enum names in the condition independently of both roles.
        condition = sources[source].partition("「")[0]
        stated = set(re.findall(r"[（(]([^()（）]+)[）)]", condition)) & values
        require(stated <= set(inputs[tag]), "引文中的枚举参数与目标输入不符。")
        require(label and label != old[tag]["expected"], "新文案没有改变原决定。")
        mapped[tag] = dict(input=tag, expected=label, ref=source, reason=target["reason"])
    require(mapped.keys() == eligible and len({v["expected"] for v in mapped.values()}) == 2,
            "两条修订须分别替代首轮答复的所有输入，不能影响其他规则。")
    return sources, ready(outcomes=list(mapped.values()))


def check_history(inputs, rows, old, changed, tester):
    """Verify explicit keep choices before passing affected rows to the existing resolver."""
    audit = indexed(tester["decisions"], "case")
    require(audit.keys() == indexed(rows, "id").keys(), "测试岗须对每条历史断言作出决定。")
    tags = {tuple(args): tag for tag, args in inputs.items()}
    edits = []
    for row in rows:
        tag = tags.get(tuple(row["args"]))
        item = audit[row["id"]]
        if tag in changed:
            edits.append(item)
        else:
            require(tag in old and item["action"] == "keep" and item["reason"].strip()
                    and item["rule"] == old[tag]["ref"], "未受影响的断言必须保留并引用原依据。")
    return edits
