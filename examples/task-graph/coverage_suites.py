"""Render the reviewed migration. Domain probes and split tests are never delivered."""
import posixpath
import re
from pathlib import PurePosixPath

from coverage_project import inventory
from history_update import replace_lines
from module_coverage import paths
from rule_contract import effect, indexed, require
from rule_gap import literal
from rule_verify import generated


def contract(data, response):
    require(response["state"] == "ready" and not response["question"] and not response["question_ref"],
            "协调者尚未确认全部业务规则。")
    outcomes = indexed(response["outcomes"], "input")
    require(outcomes.keys() == data["inputs"].keys(), "协调者未覆盖完整输入域。")
    channels = {args[0] for args in data["inputs"].values()}
    for tag, item in outcomes.items():
        ref, _ = effect(item, data["segments"])
        condition = data["segments"][ref].partition("「")[0]
        named = set(re.findall(r"[（(]([^()（）]+)[）)]", condition)) & channels
        require(not named or named == {data["inputs"][tag][0]}, "引文指定的渠道与本次输入不符。")
    return {tag:dict(ref=item["ref"], expected=item["expected"]) for tag,item in outcomes.items()}


def arguments(args):
    return ", ".join(map(literal, args))


def probes(data, targets):
    path = next(iter(data["tests"]))
    directory = posixpath.dirname(path)
    aliases = {endpoint:f"api{i}" for i,endpoint in enumerate(data["routes"])}
    core = data["core"]
    imports = [f"import {{ {data['routes'][core]['name']} as original }} from './original';"]
    for endpoint, alias in aliases.items():
        module = posixpath.relpath(endpoint.removesuffix(".ts"), directory)
        if not module.startswith("."):
            module = "./" + module
        imports.append(f"import {{ {data['routes'][endpoint]['name']} as {alias} }} from {literal(module)};")
    assertions = {}
    for endpoint, tag, args in paths(data):
        label = targets[tag]["expected"]
        rhs = literal(label) if label else f"original({arguments(data['inputs'][tag])})"
        prefix = literal(data["routes"][endpoint]["prefix"])
        call = f"{aliases[endpoint]}({arguments(args)})"
        assertions[f"{endpoint}::{tag}"] = f"expect({call}).toBe({prefix} + {rhs});"
    tests, keys = generated(path, "domain", imports, assertions)
    tests[posixpath.join(directory,"original.ts")] = data["code"][core]
    require(not tests.keys() & (data["tests"].keys() | data["code"].keys()), "探针覆盖了项目文件。")
    return tests, keys


def changes(data, targets, measured):
    failures = {tuple(key.rsplit("::", 1)) for _, _, key in measured["failed"]}
    changed = {tag for endpoint,tag in failures if endpoint == data["core"]}
    require(changed and failures == {(ep,tag) for ep,tag,_ in paths(data) if tag in changed},
            "共享规则与展示路径的基线差异不一致。")
    require(all(targets[tag]["expected"] for tag in changed), "保留项不能自行改动。")
    return changed


def require_changed_clauses(data, targets):
    """Check the exercise itself, independently of agreement between the two roles."""
    clauses = {ref for ref, text in data["segments"].items() if "改为「" in text}
    sources = [targets[tag]["ref"] for tag in data["changed"]]
    require(clauses and set(sources) == clauses and len(sources) == len(clauses),
            "本实验要求每条明确修订各自对应一个实测变化，不能遗漏或扩到其他输入。")


def require_trial_scope(data, targets, plan):
    require_changed_clauses(data, targets)
    require({d["action"] for d in plan["decisions"]} == {"keep", "update"} and
            {a["endpoint"] == data["core"] for a in plan["additions"]} == {True, False} and
            {r["kind"] for r in plan["relations"]} == {"duplicate", "independent"},
            "实验未覆盖同步更新、保留、两层补建及两种跨文件关系。")


def render(data, plan):
    tests = replace_lines(data["tests"], plan["changes"]) if plan["changes"] else data["tests"].copy()
    for item in plan["additions"]:
        path = item["source"]
        body, mode = tests[path]
        require(body.endswith(b"\n});\n"), "需要顶层 describe 作为唯一测试组。")
        call = f"{data['routes'][item['endpoint']]['name']}({arguments(item['args'])})"
        text = (f"\n  it({literal(item['title'])}, () => {{\n"
                f"    expect({call}).toBe({literal(item['expected'])});\n"
                "  });\n});\n")
        tests[path] = body[:-4] + text.encode(), mode
    return tests


def layout(data, plan, tests):
    """Resolve new symbolic IDs to actual source lines and check retained assertions verbatim."""
    rows, endpoints = inventory(data["runner"], tests, data["routes"], data["inputs"])
    require(endpoints == data["endpoints"], "受测入口被改动。")
    actual = indexed(rows, "id")
    edits = {(edit["source"], edit["line"]):edit["after"] for edit in plan["changes"]}
    for row, decision in zip(data["rows"], plan["decisions"], strict=True):
        quote = edits.get((row["source"], row["line"]), row["quote"])
        require(actual.pop(row["id"], None) == dict(row, quote=quote, expected=decision["after"]),
                "历史断言调用、归属、位置或文案已改变。")
    added = {(a["source"],a["title"]):a for a in plan["additions"]}
    for row in actual.values():
        item = added.pop((row["source"],row["title"]), None)
        require(item and all(item[k] == row[k] for k in ("endpoint","args","normalized","expected")),
                "补建用例与批准范围不一致。")
        row["id"] = item["id"]
    require(not added, "缺少补建断言。")
    return rows


def groups(rows):
    return {(r["source"], r["suite"], r["title"]) for r in rows}


def separate(tests, rows):
    files, keys = {}, set()
    for path,(body,_) in tests.items():
        lines = body.decode().splitlines()
        subject, = [line for line in lines if line.strip().startswith("import ")
                    and not re.search(r"""from\s*['"]vitest['"]""", line)]
        checks = {r["id"]:lines[r["line"]-1].strip() for r in rows if r["source"] == path}
        label = "each-" + PurePosixPath(path).name.removesuffix(".spec.ts")
        part, ids = generated(path, label, [subject], checks)
        require(not part.keys() & (files.keys() | tests.keys()), "拆分套件路径冲突。")
        files.update(part)
        keys.update(ids)
    require(len(keys) == len(rows), "逐行断言丢失。")
    return files, keys


def loosen(data, plan, tests, rows):
    """Synthetic control only. Drop prefix precision from one updated caller."""
    by_id = indexed(rows, "id")
    for item in plan["decisions"]:
        route = data["routes"][item["endpoint"]]
        if item["action"] == "update" and route["prefix"]:
            row = by_id[item["case"]]
            required = row["expected"].removeprefix(route["prefix"])
            weak = f"expect({row['call']}).toContain({literal(required)});"
            return replace_lines(tests, [dict(source=row["source"], line=row["line"],
                                              before=row["quote"], after=weak)]), row["id"], weak
    raise ValueError("本对照需要一个已更新的展示入口。")
