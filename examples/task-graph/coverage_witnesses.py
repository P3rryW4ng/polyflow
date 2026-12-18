"""Check proposed protection relationships using private, one-fault fixture copies."""
from coverage_suites import groups, loosen, separate
from rule_contract import require
from rule_gap import literal


def witnesses(relations, failures):
    result = []
    for item in relations:
        left, right = item["left"], item["right"]
        both = [k for k, ids in failures.items() if left in ids and right in ids]
        split = [k for k, ids in failures.items() if (left in ids) != (right in ids)]
        if item["kind"] == "duplicate":
            require(both and not split, "重复覆盖缺少共同失败证据或存在可区分样本。")
        else:
            require(split, "独立保护缺少一边失败另一边通过的反例。")
        result.append(dict(left=left, right=right, kind=item["kind"], both=both, split=split))
    return result


def mutants(data, decision):
    """Inject an old path or drop one presentation prefix for one input, after review."""
    target = data["target"]
    core = data["core"]
    names = [p["name"] for p in data["signature"]["parameters"]]
    for tag in decision["changed"]:
        args = data["inputs"][tag]
        guard = " && ".join(f"{n} === {literal(v)}" for n,v in zip(names,args,strict=True))
        before = data["code"][core][0].decode()
        original = data["signature"]["name"]
        old = before.replace("export function " + original + "(", "function previous(", 1)
        body = target[core][0].decode()
        insert = f"\n  if ({guard}) return previous({', '.join(names)});"
        changed = body.replace("{", "{" + insert, 1) + "\n" + old
        ids = {r["id"] for r in decision["layout"] if r["normalized"] == args}
        yield f"restore-{tag}", target | {core:(changed.encode(), False)}, ids
    # This part deliberately targets the direct return shape in gallery-modules only.
    for i, row in enumerate(decision["layout"]):
        path = row["endpoint"]
        if path == core:
            continue
        route = data["routes"][path]
        value, flag = map(literal, row["args"])
        old = f"return '{route['prefix']}' + "
        new = f"return (status === {value} && cancelled === {flag} ? '' : {literal(route['prefix'])}) + "
        body = target[path][0].decode()
        require(body.count(old) == 1, "示例展示函数形状已变，不能生成前缀反例。")
        ids = {r["id"] for r in decision["layout"] if r["endpoint"] == path and r["args"] == row["args"]}
        if row["id"] == min(ids):
            yield f"prefix-{i}", target | {path:(body.replace(old,new).encode(),False)}, ids


def challenge(data, decision, tests, measure):
    rows = decision["layout"]
    weak, weakened, _ = loosen(data, decision, tests, rows)
    split, keys = separate(tests, rows)
    failures, missed = {}, []
    for name, code, expected in mutants(data, decision):
        evidence = measure("faults/"+name, code, split, keys)
        failures[name] = {key[-1] for key in evidence["failed"]}
        require(failures[name] == expected and expected, "实际失败位置与单点反例预期不一致。")
        if expected == {weakened}:
            exact = measure("faults/"+name+"-exact", code, tests, groups(rows))
            control = measure("faults/"+name+"-control", code, weak, groups(rows))
            victim = [r for r in rows if r["id"] == weakened]
            require(set(map(tuple,exact["failed"])) == groups(victim) and not control["failed"],
                    "未证实放宽比较造成漏检。")
            missed.append(name)
    require(missed, "缺少能区分精确版与放宽版的实测反例。")
    return dict(failed={k:sorted(v) for k,v in failures.items()}, escaped=missed,
                pairs=witnesses(decision["relations"], failures))
