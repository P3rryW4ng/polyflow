"""Testers classify cross-file protections before the independent inventory check."""
from common import STR, array, obj
from coverage_relations import check_relations
from rule_contract import choice, edits_for, indexed, require
from rule_gap import literal

AUDIT = obj(dict(
    decisions=array(obj(dict(case=STR, action=choice("keep","update"), expected=STR, ref=STR, reason=STR))),
    additions=array(obj(dict(id=STR, source=STR, when=array(STR), title=STR, expected=STR, ref=STR, reason=STR))),
    relations=array(obj(dict(left=STR, right=STR, kind=choice("duplicate","independent"), reason=STR)))))
BRIEF = """独立核对退票需求、旧源码、各文件的实际导入和调用。程序只提供历史断言编号，不给出覆盖结论。
decisions 逐条填写每一旧断言，case 用原编号。保留用 keep，新目标改变时用 update。重复覆盖也要同步，不能删除。
expected 填预期完整字符串（含本入口实际前缀，保留项也填写），ref 逐字填决定核心文案的原文行 id。
对实际输出发生变化的输入，每个能直接调用的公开入口都须有自己的精确断言。已有同一入口同一输入的断言不用重复补建。
additions 只允许补建相对于旧源码确实改变了输出、同时又缺少历史断言的入口和输入组合。
原有行为未变的缺口由程序另行临时穷举，不要写进交付测试或新关系。所有历史断言仍须参与覆盖关系判断。
id 自定且唯一，source 选择已经导入该函数的现有测试文件，when 按这个入口的实际形参顺序，
填精确实参字符串数组，布尔值用 true 或 false 字符串。title 是新的独立用例标题。无需提交源码。
最后核对更新、保留和补建后的全部断言。在不同测试文件中，凡沿调用链最终命中相同业务输入的断言，
逐对列出 relations（每对仅一次，含新增项，用原编号或新增 id）。同一输入有多条时列全两两组合。
完全相同的生产入口、参数和精确预期用 duplicate，经过不同入口且另有保护作用用 independent。
reason 用中文简述具体依据，独立保护应说明哪种错误会被其中一个入口独自检出。不要声称已运行。"""


def proposal(data):
    return dict(data["payload"], cases={row["id"]:row["quote"] for row in data["rows"]},
                role_contract=BRIEF)


def paths(data):
    for endpoint, route in data["routes"].items():
        if "calls" in route:
            for tag, values in route["calls"].items():
                yield endpoint, tag, values
            continue
        for tag, args in data["inputs"].items():
            if route["channel"] is None:
                yield endpoint, tag, args
            elif route["channel"] == args[0]:
                yield endpoint, tag, args[1:]


def reconcile(data, targets, plan):
    decision, updated = reconcile_edits(data, targets, plan)
    pairs = check_relations(updated + decision["additions"], plan["relations"])
    return dict(decision, relations=pairs)


def reconcile_edits(data, targets, plan):
    """Index by resolved endpoint *and* arguments. Never deduplicate an existing assertion."""
    rows = data["rows"]
    decisions = indexed(plan["decisions"], "case")
    require(decisions.keys() == indexed(rows, "id").keys(), "历史断言决定不全或未知。")
    tags = {tuple(args):tag for tag, args in data["inputs"].items()}
    missing = {(endpoint, tag):args for endpoint, tag, args in paths(data) if tag in data["changed"]}
    original = {}
    updated, details = [], []
    titles = {(r["source"],r["title"]) for r in rows}
    for row in rows:
        endpoint = row["endpoint"]
        tag = tags[tuple(row["normalized"])]
        identity = endpoint, tuple(row["args"])
        previous = original.setdefault(identity, (tag, row["expected"]))
        require(previous == (tag, row["expected"]), "同一入口同一调用的旧预期或业务输入冲突。")
        item = decisions[row["id"]]
        target = targets[tag]
        expected = data["routes"][endpoint]["prefix"] + target["expected"] if target["expected"] else row["expected"]
        action = "keep" if row["expected"] == expected else "update"
        require((action == "update") == (tag in data["changed"]) and
                item["action"] == action and item["expected"] == expected and
                item["ref"] == target["ref"] and item["reason"].strip(),
                f"{row['id']} 没有按本入口的调用、完整文案和来源核对。")
        missing.pop((endpoint, tag), None)
        updated.append(dict(row, expected=expected))
        details.append(dict(case=row["id"], input=tag, endpoint=endpoint, action=action,
                            before=row["expected"], after=expected, ref=target["ref"]))
    added = []
    for item in plan["additions"]:
        endpoint = data["endpoints"].get(item["source"])
        hits = [key for key, args in missing.items() if key[0] == endpoint and item["when"] ==
                [literal(a) if isinstance(a, bool) else a for a in args]]
        require(len(hits)==1, "补建越界、入口选错或同一入口已有覆盖。")
        _, tag = hits[0]
        args = missing.pop(hits[0])
        route = data["routes"][endpoint]
        title = item["title"]
        require(item["expected"] == route["prefix"] + targets[tag]["expected"]
                and item["ref"] == targets[tag]["ref"] and item["reason"].strip()
                and title.strip() and title.splitlines() == [title] and len(title)<=160
                and (item["source"],title) not in titles, "补建的文案、标题或依据不符。")
        titles.add((item["source"],title))
        added.append(dict(item, endpoint=endpoint, args=args, normalized=data["inputs"][tag]))
    require(not missing, "仍有入口缺少回归用例。")
    indexed(updated + added, "id")
    return dict(decisions=details, changes=edits_for(rows, details), additions=added), updated
