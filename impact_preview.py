"""Read-only test planning. A preview can never serve as delivery evidence."""
import json
from pathlib import Path
import tempfile

from common import (STR, WorkflowError, array, canonical, obj, safe_path, save, sha,
                    snapshot_digest, text_files)
import typescript_history
import typescript_trace as trace
import compatibility
from copy_business import KEY as REGISTERED_CASE
from typescript_trace import require
from typescript_vitest import prepare

MATERIAL = "impact-preview.json"
SOURCES = ("sources.json", "contract.json", "project.json")
BOUND_INPUTS = (*SOURCES, "standards.json", "public-symbols.json")
TARGET = obj(dict(input=STR, expected=STR, acceptance=STR))
SCOPE = obj(dict(changes=array(TARGET), questions=array(STR)))
PLAN = obj(dict(outputs=array(obj(dict(input=STR, expected=STR))), update=array(STR), keep=array(STR),
                add=array(obj(dict(function=STR, input=STR))), questions=array(STR)))
SCOPE_GUIDE = """本轮是只读影响分析。根据合同原文和旧核心函数独立核对每种输入。
只列本次需要改变返回值的 inputs 编号，每个编号一条 changes。input 使用 i 开头的编号，
expected 填原文明示的核心目标字符串（不含调用方前缀），acceptance 填支持该输出的验收编号。
沿用项不列。不能确定的范围、无法按核心输入表达的需求或需要改转发关系时在 questions 说明。"""
PLAN_GUIDE = """只读预览，不交代码。读合同原文、旧实现和历史断言，独立判断哪些输入输出改变。
outputs 逐项列出所有需要改变核心返回值的 inputs 编号 input 和目标原文 expected。每个 i 编号只写一次，不带上层前缀。
history 每条 h 编号必须且只能出现一次，已有预期需改变放 update，其余放 keep。
对每个确实改变输出的核心输入，逐个核对各入口能否到达它。该入口缺少该输入的历史断言时，
在 add 列出 function（实际入口函数名）和 input（该组合对应的核心 i 编号）。
仅为这次变更补缺，禁止给未变化或该入口不可能到达的输入补建。输入编号在所有层共用。
若映射有歧义、要求变更调用方式或无法明确预期，在 questions 说明，不要猜测。"""


def _line(value, limit=160):
    require(isinstance(value, str) and value.strip() and value.isprintable() and len(value) <= limit,
            "预览字段不可安全显示或超长。")
    return value


def _args(values):
    return ", ".join(json.dumps(v, ensure_ascii=False) for v in values)


def _transfer(step):
    """Describe only transformations the static reader proved."""
    def arg(node):
        if "param" in node:
            return node["param"]
        if "literal" in node:
            return json.dumps(node["literal"], ensure_ascii=False)
        if "not" in node:
            return "!" + node["not"]
        return f'{node["choose"]} ? "{node["yes"]}" : "{node["no"]}"'

    if "args" not in step:
        return "共享规则，按输入决定文案"
    prefix = f'保留前缀「{step["prefix"]}」，' if step["prefix"] else ""
    return _line(prefix + step["imported"] + "(" + ", ".join(map(arg, step["args"])) + ")", 320)


def _targets(scope, contract, core, rows, routes):
    evidence = {row["id"]:row["evidence"] for row in contract["acceptance"]}
    targets = {}
    for item in scope["changes"]:
        key = item["input"]
        expected = _line(item["expected"])
        ref = _line(item["acceptance"], 60)
        require(key in core and key not in targets, "变更输入缺失或不唯一。")
        cite = next((e for e in evidence.get(ref, []) if any(
            left + expected + right in e["quote"] for left, right in ("「」","“”","『』","''",'""'))), None)
        require(cite, "请在需求中用引号标明每种条件对应的完整目标文案。")
        quote = _line(" ".join(cite["quote"].split()), 480)
        targets[key] = dict(input=key, core_args=core[key], expected=expected,
                            acceptance=ref, source=_line(cite["ref"]), quote=quote)
    require(targets, "未找到可以核实的输出变化。")
    for row in rows:
        target = targets.get(row["input"])
        if target:
            require(row["expected"] != routes[row["entry"]]["prefix"] + target["expected"],
                    "变更项与已有断言相同，需重新核对需求范围。")
    return targets


def reconcile(steps, routes, chain, history, contract, scope, proposal):
    """Cross-check two independent readings, then expand each input into reachable callers."""
    require(not scope["questions"] and not proposal["questions"], "岗位对影响范围仍有疑问，请确认业务输入和目标输出。")
    targets = _targets(scope, contract, routes[chain[-1]]["calls"], history.values(), routes)
    require(sorted((item["input"], item["expected"]) for item in proposal["outputs"]) ==
            sorted((key, value["expected"]) for key,value in targets.items()),
            "两岗对发生变化的输入或完整目标文案判断不一致。")
    layers = []
    expected = {"update": [], "keep": [], "add": []}
    for path in chain:
        route = routes[path]
        name = route["name"]
        decisions = []
        covered = set()
        for key, row in history.items():
            if row["entry"] != path:
                continue
            tag = row["input"]
            covered.add(tag)
            action = "update" if tag in targets else "keep"
            expected[action].append(key)
            old = _line(row["expected"])
            new = route["prefix"] + targets[tag]["expected"] if action == "update" else old
            decisions.append(dict(action=action, input=tag, args=row["args"], old=old, expected=new,
                                  file=row["file"], line=row["line"]))
        for tag, target in targets.items():
            if tag in route["calls"] and tag not in covered:
                expected["add"].append((name, tag))
                decisions.append(dict(action="add", input=tag, args=route["calls"][tag],
                                      expected=route["prefix"] + target["expected"]))
        layers.append(dict(function=name, file=path, transfer=_transfer(steps[path]), decisions=decisions))
    actual = dict(update=proposal["update"], keep=proposal["keep"],
                  add=[(a["function"], a["input"]) for a in proposal["add"]])
    require(all(sorted(actual[k]) == sorted(v) for k,v in expected.items()),
            "测试岗的逐条建议与需求范围或可达调用路径不一致，已停止，不展示部分清单。")
    require(sum(map(len, expected.values())) <= 96, "影响项太多，请缩小预览范围。")
    return dict(layers=layers, changes=list(targets.values()), counts={k:len(v) for k,v in expected.items()},
                parameters=[_line(p["name"],64) for p in steps[chain[-1]]["parameters"]])


AUTO_GUIDE = """
本轮有完整的静态转发链 caller_chain 和各入口可达的核心输入编号，按真实映射决定影响范围。
变更只在对应条件的核心输出中表达。上游不能到达的输入无需新增入口；原有前缀、分隔符和其他输入保持原状，
程序会将所有可达输入的完整输出逐层与原实现对照。这类保留要求无需改变转发关系。
preserve_ids 仅列完全由上述对照覆盖、没有要求改变行为的验收编号，不含 changes/outputs 对应项，
也不含由 compatibility 单独验证的兼容要求。不要漏掉合同中的变化或将它们当作保留项。
旧调用的原声明类型与运行时值可能不同。以需求原话为准，不把 verification_hint 的举例当成附加需求。
如确有无法核实的条件，在 questions 中说明具体未决点，不要猜测。
"""


def _coverage(contract, preview, scope, plan):
    """Every acceptance needs an agreed change, a legacy case or the exhaustive preservation check."""
    explicit = {row["acceptance"] for row in preview["changes"]}
    if gap := preview.get("compatibility"):
        require(gap["scope"]["acceptance"] == gap["assessment"]["acceptance"], "两岗的兼容验收编号不一致。")
        explicit.add(gap["assessment"]["acceptance"])
    required = {row["id"] for row in contract["acceptance"]}
    expected = sorted(required - explicit)
    require(explicit <= required and expected == sorted(scope["preserve_ids"]) == sorted(plan["preserve_ids"]),
            "验收项与变更、兼容保护或逐层保留对照无法一一核实，已停止。")
    preview["preserve_ids"] = expected


def _inspect(runner, original, rooms, contract, requirements=None, *, automatic=False):
    paths = runner.plan["production_files"]
    for path in [*paths, *runner.plan["test_files"]]:
        _line(safe_path(path))
    try:
        steps = trace.parse(runner, {p:original[p] for p in paths})
        routes, chain = trace.resolve(steps)
    except WorkflowError as error:
        reason = str(error).replace("，停止自动迁移。", "。")
        raise WorkflowError(reason + "请确认实际调用目标和输入映射后重新预览。") from error
    rows = typescript_history.inventory(runner, original, routes, chain)
    require(0 < len(rows) <= 64, "预览仅支持 1 至 64 条历史断言。")
    history = {f"h{i}":row for i,row in enumerate(rows, 1)}
    core = chain[-1]
    names = [p["name"] for p in steps[core]["parameters"]]
    inputs = {tag:dict(zip(names, args, strict=True)) for tag,args in routes[core]["calls"].items()}
    shared = dict(contract=contract, inputs=inputs)
    tester = dict(shared, role_contract=PLAN_GUIDE, sources=text_files(original, paths),
                  history=history, reachable={routes[p]["name"]:list(routes[p]["calls"]) for p in chain})
    coordinator = dict(shared, role_contract=SCOPE_GUIDE, core=text_files(original, [core]))
    scope_schema, plan_schema = SCOPE, PLAN
    discover = requirements is not None and REGISTERED_CASE not in json.loads(original["package.json"][0])
    if discover:
        scope_schema, plan_schema = compatibility.schema(SCOPE), compatibility.schema(PLAN, tester=True)
        coordinator["role_contract"] += compatibility.GUIDE
        tester["role_contract"] += compatibility.TEST_GUIDE
        coordinator["request_segments"] = tester["request_segments"] = [
            s for document in requirements for s in document["segments"]]
    if automatic:
        scope_schema = obj(dict(scope_schema["properties"], preserve_ids=array(STR)))
        plan_schema = obj(dict(plan_schema["properties"], preserve_ids=array(STR)))
        for docs in (coordinator, tester):
            docs["role_contract"] += AUTO_GUIDE
            docs["caller_chain"] = [dict(function=routes[p]["name"], transfer=_transfer(steps[p]),
                                         reachable=list(routes[p]["calls"])) for p in chain]
    require(max(len(canonical(d)) for d in (coordinator, tester)) <= 220000, "预览材料过多，请缩小影响范围。")
    scope = rooms.call("coordinator", coordinator, scope_schema)
    # The tester never sees the coordinator's proposed input set.
    plan = rooms.call("tester", tester, plan_schema)
    if automatic and (scope["questions"] or plan["questions"]):
        problems = [f"{role}：" + _line(" ".join(question.split()), 400)
                    for role, data in (("协调者",scope),("测试者",plan)) for question in data["questions"][:1]]
        rooms.check(problems)
        raise WorkflowError("影响分析未通过。" + " ".join(problems)[:405])
    preview = reconcile(steps, routes, chain, history, contract, scope, plan)
    if discover:
        compatibility.qualify(preview, history, contract, requirements, scope, plan)
    if automatic:
        _coverage(contract, preview, scope, plan)
    return preview


def analyze(plan, original, rooms, contract, out, base, *, automatic=False):
    with tempfile.TemporaryDirectory(prefix="polyflow-impact-") as tmp:
        runner = prepare(Path(tmp).resolve()/"dependencies", original, plan)
        try:
            sources = json.loads((out/"sources.json").read_bytes())
            preview = _inspect(runner, original, rooms, contract, sources, automatic=automatic)
            phase = "impact_preview"
        except WorkflowError as exc:
            phase = "impact_unresolved"
            preview = {"reason":_line(str(exc), 500)}
    record = dict(phase=phase, job=out.parent.name, base=base, snapshot=snapshot_digest(original),
                  inputs={f:sha((out/f).read_bytes()) for f in BOUND_INPUTS}, **preview)
    rooms.check(record)
    save(out/MATERIAL, record)
    return dict(status=phase, preview_sha256=sha((out/MATERIAL).read_bytes()),
                workflow_steps=["impact-preview"])


def _verified(folder, report):
    from archive_job import _data, _json
    require(_json(folder/"report.json") == report, "预览结果已变化。")
    body = _data(folder/MATERIAL)
    require(sha(body) == report["preview_sha256"], "预览摘要不一致。")
    data = json.loads(body)
    # Older previews remain readable but never authorize execution.
    files = SOURCES if set(data["inputs"]) == set(SOURCES) else BOUND_INPUTS
    require(data["phase"] == report["status"] and data["base"] == report["base_commit"]
            and data["job"] == folder.parent.name
            and data["inputs"] == {f:sha(_data(folder/f)) for f in files}, "预览来源已变化。")
    return data


def _summary(data):
    if data["phase"] == "impact_unresolved":
        return ["影响范围未确认，已停止预览", data["reason"], "未生成测试建议。"]
    totals = data["counts"]
    layers = data["layers"]
    lines = ["只读影响预览 · 静态分析，未运行测试",
             f"建议更新 {totals['update']} 条，补建 {totals['add']} 条，保留 {totals['keep']} 条断言",
             "基线调用链 " + " → ".join(layer["function"] for layer in layers)]
    rules = {}
    for i, item in enumerate(data["changes"], 1):
        rules[item["input"]] = f"变更{i}"
        values = item["core_args"]
        labels = data["parameters"]
        condition = "，".join(f"{label}={json.dumps(value, ensure_ascii=False)}"
                              for label,value in zip(labels, values, strict=True))
        lines.append(f'变更{i}（{item["acceptance"]}）{condition} → 「{item["expected"]}」')
    for quote in dict.fromkeys(item["quote"] for item in data["changes"]):
        lines.append("需求依据  " + quote)
    if gap := data.get("compatibility"):
        case, assessment = gap["case"], gap["assessment"]
        action = "补建" if assessment["action"] == "add" else "保留"
        lines.extend((f'兼容保护（已计入上方统计）{action} {case["function"]}({_args(case["args"])}) →「{case["expected"]}」',
                      "原文  " + assessment["quote"], "测试岗依据  " + assessment["reason"]))
    lines.append("已有断言命中变更则更新，可达但缺少对应断言则补建，其余保留。")
    for layer in layers:
        affected = {row["input"] for row in layer["decisions"] if row["action"] != "keep"}
        reach = "、".join(rule for key,rule in rules.items() if key in affected) or "未命中变更"
        lines.append(f'{layer["function"]}（{layer["file"]}）  {reach} · {layer["transfer"]}')
        for row in layer["decisions"]:
            if row["action"] == "keep":
                continue
            rule = rules[row["input"]]
            args = _args(row["args"])
            if row["action"] == "update":
                lines.append(f'  更新 {row["file"]}:{row["line"]}（{rule}）「{row["old"]}」→「{row["expected"]}」')
            else:
                lines.append(f'  补建 {layer["function"]}({args})（{rule}）→「{row["expected"]}」')
        for row in layer["decisions"]:
            if row["action"] == "keep":
                lines.append(f'  保留 {row["file"]}:{row["line"]}（{_args(row["args"])}）→「{row["old"]}」')
        if not layer["decisions"]:
            lines.append("  无可达变更，也无登记的原断言。")
    return lines


def execution_limit(data):
    for layer in data["layers"]:
        actions = {row["action"] for row in layer["decisions"]}
        if actions == {"add"}:
            return f'{layer["function"]} 没有可安全追加用例的直接测试文件，本次只能预览。'
    return None


def handoff(folder, response):
    """Render only the sealed preview. Do not inspect the working copy or evaluate a test."""
    report = response.get("result", {})
    phase = report.get("status", response["state"])
    extra = {}
    automatic = response.get("automatic") is True
    if response["state"] == "finished" and phase in ("impact_preview", "impact_unresolved"):
        try:
            data = _verified(folder, report)
            lines = _summary(data)
            extra["impact"] = data
            if phase == "impact_preview" and set(data["inputs"]) == set(BOUND_INPUTS):
                if reason := execution_limit(data):
                    lines.append(reason)
                elif not automatic:
                    extra.update(can_confirm_preview=True, preview_id=report["preview_sha256"])
        except (OSError, ValueError, TypeError, KeyError, IndexError):
            phase = "impact_unresolved"
            lines = ["预览证据无法核验，已隐藏建议。请重新预览。"]
    elif phase == "needs_clarification":
        lines = ["影响预览等待需求澄清"]
    elif response["state"] == "running":
        lines = ["自动模式 · 正在分析需求与测试影响" if automatic else "正在进行只读影响预览"]
    else:
        phase = "blocked"
        lines = ["自动分析受阻" if automatic else "影响预览受阻",
                 " ".join(str(report.get("reason") or response.get("error") or "请核对本次预览的执行环境。").split())[:250]]
    lines.append("未修改源码或历史测试，未生成交付补丁。")
    return dict(phase=phase, reply="\n".join(lines), original_writeback="not_applied",
                candidate_commit=None, review_commit=None, code_location=None, writeback_target=None, **extra)
