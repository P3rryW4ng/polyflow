"""Prove uncovered inputs against the full inventory and append exact, independent Vitest cases."""
import json

from common import STR, array, obj
from history_update import replace_lines
from rule_contract import COMMON, TESTER, covered, edits_for, indexed, require
from rule_delta import MASK
from vitest_history import HistoryRunner

COVERAGE = obj(dict(**TESTER["properties"], additions=array(obj(dict(
    when=array(STR), rule=STR, title=STR, reason=STR)))))
AUDIT = COMMON + """
请只根据问答判断第二次答复实际改变的条件，归纳为 rules，ref 填 answer-2，规则 id 互异。
cases 是完整历史断言清单。逐项比较实际调用参数。已有断言覆盖本轮变化时，在 decisions 中给出
case、对应 rule 和处理理由，期望变化选 update。其他历史行默认保留，不列出。
若有变更输入未被历史断言覆盖，逐个在 additions 中给出精确参数 when、对应 rule、独立用例标题 title
和缺口依据 reason。不要重复覆盖已有输入。无对应项的数组留空。程序负责生成源码，无需写代码。
""" + MASK


def additions(data, selected, delta, tester):
    """A passing generated domain probe is no substitute for a delivered regression test."""
    covered_args = {tuple(r["args"]) for r in data["rows"]}
    missing = {t for t, args in selected.items() if tuple(args) not in covered_args}
    rules = indexed(tester["rules"], "id")
    titles = {r["title"] for r in data["rows"] if "title" in r}
    result = []
    for case in tester.get("additions", []):
        hits = covered(data["inputs"], case["when"])
        require("*" not in case["when"] and len(hits) == 1 and hits <= missing,
                "新增断言必须精确对应尚未覆盖的变更输入，不能越界或重复。")
        tag, = hits
        rule = rules.get(case["rule"])
        require(rule and tag in covered(data["inputs"], rule["when"]), "新增用例未绑定命中的规则。")
        title = case["title"].strip()
        require(title and title not in titles and title.splitlines() == [title] and len(title) <= 160
                and case["reason"].strip(), "新增用例缺少独立标题或缺口依据。")
        titles.add(title)
        result.append(dict(input=tag, title=title, reason=case["reason"], **delta["outcomes"][tag]))
        missing.remove(tag)
    require(not missing, "仍有变更输入没有对应的回归断言。")
    return result


def literal(value):
    return json.dumps(value, ensure_ascii=False)


def append_cases(data, verdict):
    """Apply authorized replacements before appending independent cases to the original describe."""
    changes = verdict["changes"]
    require(verdict["additions"] and (not changes or len(changes) == len(verdict["additions"]) == 1),
            "混合修订限更新一条历史断言并补建一个用例。")
    tests = replace_lines(data["tests"], changes) if changes else data["tests"]
    path, = tests
    body, mode = tests[path]
    prefix, end = body.decode().removesuffix("\n"), "});"
    require(prefix.endswith("\n" + end) and body.endswith(b"\n"), "不支持的测试文件结尾。")
    lines = [prefix[:-len(end)]]
    api = data["payload"]["signature"]["name"]
    for item in verdict["additions"]:
        tag = item["input"]
        label = verdict["outcomes"][tag]
        require(item["expected"] and label == dict(ref=item["ref"], expected=item["expected"]),
                "新增断言与受理的目标不一致。")
        args = ", ".join(map(literal, data["inputs"][tag]))
        lines.extend([f'  it({literal(item["title"])}, () => {{',
                      f'    expect({api}({args})).toBe({literal(label["expected"])});', '  });'])
    return {path: (("\n".join([*lines, end, ""])).encode(), mode)}


def expected_history(data, verdict):
    """Only the approved literal and its exact assertion text may differ in the new inventory."""
    rows = data["rows"].copy()
    if not verdict["changes"]:
        return rows, set()
    decisions = verdict["decisions"]
    require(len(rows) == len(decisions) and edits_for(rows, decisions) == verdict["changes"],
            "历史断言修改与逐条决定不一致。")
    index = next(i for i, item in enumerate(decisions) if item["action"] == "update")
    row, item = rows[index], decisions[index]
    tag = item["input"]
    require(row["args"] == data["inputs"][tag] and item["after"]
            and verdict["outcomes"][tag] == dict(ref=item["ref"], expected=item["after"]),
            "更新断言与受理的目标不一致。")
    rows[index] = dict(row, expected=item["after"], quote=verdict["changes"][0]["after"])
    return rows, {data["cases"][row["title"]]}


def prove_gap(data, verdict, folder, inventory, *, replay):
    """Require a real failure on the approved previous source before inviting the developer."""
    suite = append_cases(data, verdict)
    path, = suite
    rows = inventory(data["runner"], path, suite[path][0])
    old, updated = expected_history(data, verdict)
    extra = rows[len(old):]
    require(rows[:len(old)] == old and len(extra) == len(verdict["additions"]),
            "历史断言存在未授权变化或补建数量不符。")
    for row, item in zip(extra, verdict["additions"], strict=True):
        require(row["args"] == data["inputs"][item["input"]] and row["title"] == item["title"]
                and row["expected"] == item["expected"], "新增用例与测试岗决定不一致。")
    new_cases = {r["title"]: (path, r["suite"], r["title"]) for r in extra}
    cases = {**data["cases"], **new_cases}
    adapter = HistoryRunner(data)

    def measure(out, tests, keys):
        run = adapter.replay if replay or out.exists() else adapter.run
        return run(out, data["code"], tests, keys)

    red = measure(folder, suite, set(cases.values()))
    require(set(map(tuple, red["failed"])) == updated | set(new_cases.values()),
            "旧版本失败方法与更新及补建范围不符。")
    binding = dict(data["binding"], before_development=red)
    if updated:
        from rule_verify import probes, separated
        isolated, keys = separated(dict(data, rows=rows), suite, probes(data, verdict)[0])
        each = measure(folder/"each", isolated, keys)
        source, = isolated
        lines = {verdict["changes"][0]["line"], extra[0]["line"]}
        require(set(map(tuple, each["failed"])) == {(source, "", f"line-{n}") for n in lines},
                "旧版本逐条复验的失败行与更新及补建范围不符。")
        binding["before_development_each"] = each
    data["binding"] = binding
    data["augmented"] = dict(cases=cases, rows=rows, new_cases=set(new_cases.values()))
