"""Materialize only a confirmed Vitest impact plan, then re-inventory every assertion."""
from collections import defaultdict
from copy import deepcopy
import json
import posixpath
import re

from common import STR, WorkflowError, array, canonical, obj, safe_path, snapshot_digest
import impact_preview
import compatibility
from providers import check_shape
import typescript_history
import typescript_trace as trace
from typescript_trace import require

PROPOSAL = obj(dict(
    update=array(obj(dict(file=STR, line={"type":"integer"}, input=STR, expected=STR))),
    add=array(obj(dict(function=STR, input=STR, args=array(STR), title=STR, expected=STR))),
    questions=array(STR)))
GUIDE = """按已确认的 confirmed 清单逐条交付精确测试，程序负责生成 Vitest 文件。不要提交源码。
核对合同和历史，update 每项按原测试文件 file、行号 line、输入编号 input 填写新的完整 expected，
包括入口前缀。不要列保留项。add 每项填写入口 function、核心编号 input、本入口按调用顺序的 args、
独立用例标题 title 和完整 expected。args 是字符串数组，布尔量用小写字符串 "true" 或 "false"。
每项只填一次，不可改动已确认的输入和文案。新标题简短、单行，说明场景，同文件内不得与任何标题重复。
如有疑问请在 questions 说明，否则填空数组。"""


def _baseline(runner, original, preview, contract, requirements=()):
    """Rebuild the authorized file/line and caller/input sets from the frozen sources."""
    require(preview["phase"] == "impact_preview" and preview["snapshot"] == snapshot_digest(original),
            "影响预览未确认范围或基线快照已变。")
    paths = runner.plan["production_files"]
    steps = trace.parse(runner, {safe_path(p):original[p] for p in paths})
    routes, chain = trace.resolve(steps)
    rows = typescript_history.inventory(runner, original, routes, chain)
    require(0 < len(rows) <= 64, "历史断言数量超出影响预览范围。")
    history = {(safe_path(row["file"]), row["line"]):row for row in rows}
    scope = dict(changes=preview["changes"], questions=[])
    plan = dict(outputs=preview["changes"], update=[], keep=[], add=[], questions=[])
    for layer in preview["layers"]:
        for item in layer["decisions"]:
            if item["action"] == "add":
                plan["add"].append(dict(function=layer["function"], input=item["input"]))
            else:
                require(item["action"] in ("update", "keep"), "影响预览含有未知动作。")
                plan[item["action"]].append((item["file"], item["line"]))
    checked = impact_preview.reconcile(steps, routes, chain, history, contract, scope, plan)
    if gap := preview.get("compatibility"):
        compatibility.qualify(checked, history, contract, requirements,
                              {"compatibility":[gap["scope"]]}, {"compatibility":[gap["assessment"]]})
    elif requirements and impact_preview.REGISTERED_CASE not in json.loads(original.get("package.json",(b"{}",))[0]):
        compatibility.qualify(checked, history, contract, requirements, {"compatibility":[]}, {"compatibility":[]})
    require(canonical(checked) == canonical({k:preview[k] for k in checked}),
            "影响预览与基线断言、转发关系或合同不一致。")
    return routes, chain, history


def _instructions(preview, history):
    updates, additions = {}, {}
    for layer in preview["layers"]:
        name = layer["function"]
        source = next((r for r in history.values() if r["entry"] == layer["file"]), None)
        for item in layer["decisions"]:
            if item["action"] == "update":
                updates[item["file"], item["line"]] = {k:item[k] for k in ("file", "line", "input", "expected")}
            elif item["action"] == "add":
                require(source, f"{name} 没有已登记的直接测试文件，无法安全补建。")
                additions[name, item["input"]] = dict(item, function=name, file=source["file"],
                                                      suite=source["suite"], entry=source["entry"])
    gap = preview.get("compatibility")
    if gap and gap["assessment"]["action"] == "add":
        case = gap["case"]
        source = next(r for r in history.values() if r["entry"] == case["file"])
        additions[case["function"], gap["input"]] = dict(
            function=case["function"], input=gap["input"], args=case["args"], expected=case["expected"],
            file=source["file"], suite=source["suite"], entry=case["file"])
    return updates, additions


def _ask(rooms, contract, history, updates, additions):
    cases = {}
    for key, item in additions.items():
        args = [v if isinstance(v, str) else json.dumps(v) for v in item["args"]]
        cases[key] = dict(function=item["function"], input=item["input"], args=args, expected=item["expected"])
    confirmed = dict(update=list(updates.values()), add=list(cases.values()))
    docs = dict(role_contract=GUIDE, contract=contract, confirmed=confirmed, history=list(history.values()))
    if any(None in row["args"] for row in additions.values()):
        docs["role_contract"] += (" 兼容保留用例同样属于已确认的补建。按清单原样回传编号和参数，"
                                  "用字符串 null 表示实际空值，程序将其还原成真正的空值。")
    require(len(canonical(docs)) <= 220000, "测试岗材料过多，请缩小确认范围。")
    proposal = rooms.call("tester", deepcopy(docs), PROPOSAL)
    require(check_shape(PROPOSAL, proposal) and not proposal["questions"], "测试岗交付格式不符或仍有疑问。")
    pending = updates.copy()
    for row in proposal["update"]:
        require(pending.pop((row["file"], row["line"]), None) == row, "测试岗更新行、输入或完整预期与确认范围不符。")
    titles = {(r["file"], r["title"]) for r in history.values()}
    for row in proposal["add"]:
        key = row["function"], row["input"]
        title = row["title"]
        require(cases.pop(key, None) == {k:v for k,v in row.items() if k != "title"},
                "测试岗补建的入口、参数或完整预期与确认范围不符。")
        identity = additions[key]["file"], title
        require(title.strip() and title.isprintable() and len(title) <= 160 and identity not in titles,
                "补建用例标题为空、重复、不可显示或超长。")
        titles.add(identity)
        additions[key]["title"] = title
    require(not pending and not cases, "测试岗遗漏已确认的更新或补建。")


def _literal(value, delimiter='"'):
    text = json.dumps(value, ensure_ascii=False).replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
    if delimiter == "'":
        return "'" + text[1:-1].replace("'", "\\'") + "'"
    return text


# Only replace the final literal in an already AST-checked, single-line toBe call.
EXPECTED = re.compile(r"""\.\s*toBe\s*\(\s*('(?:\\.|[^'\\])*'|"(?:\\.|[^"\\])*")\s*,?\s*\)\s*;?\s*\Z""")


def _replace(quote, value):
    match = EXPECTED.search(quote)
    require(match, "无法定位 toBe 的精确字符串，停止迁移。")
    return quote[:match.start(1)] + _literal(value, match[1][0]) + quote[match.end(1):]


def _method(title, quote):
    return f"  it({_literal(title)}, () => {{\n    {quote}\n  }});\n"


def _render(original, history, updates, additions):
    grouped = defaultdict(list)
    for row in additions.values():
        # The non-null assertion is erased by TypeScript. Exercise the untyped caller
        # without widening the public signature or disabling checks on the test file.
        args = ", ".join("null!" if v is None else _literal(v) for v in row["args"])
        row["quote"] = f'expect({row["function"]}({args})).toBe({_literal(row["expected"])});'
        grouped[row["file"]].append(_method(row["title"], row["quote"]))
    tests = {}
    for path in sorted({path for path, _ in updates} | grouped.keys()):
        body, executable = original[path]
        parts = re.split(r"(\r\n|[\r\n\u2028\u2029])", body.decode())
        for key, change in updates.items():
            if key[0] != path:
                continue
            index = 2 * (key[1] - 1)
            quote = history[key]["quote"]
            require(quote in parts[index], "历史测试行与原断言不符。")
            parts[index] = parts[index].replace(quote, _replace(quote, change["expected"]), 1)
        text = "".join(parts)
        if path in grouped:
            close = re.search(r"}\s*,?\s*\)\s*;?\s*\Z", text)
            require(close, f"{path} 无法安全定位 describe 的结束位置。")
            block = ("\n" + "\n".join(grouped[path])).replace("\n", parts[1])
            text = text[:close.start()] + block + text[close.start():]
        tests[path] = text.encode(), executable
    return tests


def _verify(rows, history, updates, additions, preview):
    refs = {c["input"]:c["acceptance"] for c in preview["changes"]}
    gap = preview.get("compatibility")
    if gap:
        refs[gap["input"]] = gap["assessment"]["acceptance"]
    existing = history.copy()
    remaining = additions.copy()
    result = []
    for row in rows:
        key = row["file"], row["line"]
        before = existing.pop(key, None)
        if before:
            action = "update" if key in updates else "keep"
            expected = before
            if key in updates:
                value = updates[key]["expected"]
                expected = dict(before, expected=value, quote=_replace(before["quote"], value))
            require(row == expected, "历史断言的调用、归属、位置或预期已改变。")
            row = dict(row, old=before["expected"])
        else:
            action = "add"
            new = remaining.pop((row["function"], row["input"]), None)
            require(new and all(row[k] == v for k,v in new.items() if k != "action"),
                    "补建断言与已确认用例不符。")
        if gap and row["input"] == gap["input"]:
            row = dict(row, compatibility=True)
        result.append(dict(row, action=action, split_title=f"L{row['line']}",
                           acceptance=refs.get(row["input"], "")))
    require(not existing and not remaining, "交付中缺少历史断言或已确认的补建。")
    return dict(counts=preview["counts"], assertions=result)


def propose(runner, original, preview, contract, rooms, *, requirements=()):
    """Return changed test files only, plus a JSON inventory of the entire delivered suite."""
    try:
        routes, chain, history = _baseline(runner, original, preview, contract, requirements)
        updates, additions = _instructions(preview, history)
        _ask(rooms, contract, history, updates, additions)
        tests = _render(original, history, updates, additions)
        rows = typescript_history.inventory(runner, original | tests, routes, chain)
        return tests, _verify(rows, history, updates, additions, preview)
    except WorkflowError:
        raise
    except (KeyError, TypeError, IndexError, ValueError, AttributeError) as exc:
        raise WorkflowError("无法核实影响预览和测试清单。") from exc


def split_suite(metadata):
    """Ephemeral copies at the same paths, one Vitest method per verified assertion."""
    groups = defaultdict(list)
    for row in metadata["assertions"]:
        groups[row["file"]].append(row)
    tests = {}
    for path, rows in groups.items():
        first = rows[0]
        module = posixpath.relpath(first["entry"], posixpath.dirname(path))
        if not module.startswith("."):
            module = "./" + module
        header = ("import { describe, expect, it } from 'vitest';\n"
                  f"import {{ {first['function']} }} from {_literal(module)};\n"
                  f"describe({_literal(first['suite'])}, () => {{\n")
        body = "".join(_method(r["split_title"], r["quote"]) for r in rows)
        tests[path] = (header + body + "});\n").encode(), False
    return tests
