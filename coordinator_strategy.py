"""Built-in coordinator implementations with one source-bound downstream contract."""
from copy import deepcopy

from common import CONTRACT, STR, WorkflowError, array, canonical, obj, sha
from decision_review import DecisionMismatch, review_answers


COORD_GUIDE = """用用户语言写交付规格。每项 acceptance 的业务范围只由 requirement_sources 的主窗口原文及需求附件授权。
给每项编号，evidence 里的 ref 逐字选取 segments[].id，quote 逐字选取该片段内连续、含完整语义的原文。保留前提、否定、数量、顺序和例外；
跨片段时分别引用。系统由这些摘录生成 check 和 refs。verification_hint 描述据此可以观察的输入、操作和结果，具体实现留给开发者。
可测试的行为用 test；用户明确要求的路径等程序规则用 policy、交付流程用 review。
standards、项目符号和已有职责用来约束本单改动。用户若明确要求落实命名规范的具体条款，引用该委托原话，仅据它指定的条款细化验证。
不要把标准中的示例、潜在功能、未触及的页面或回归责任移入 acceptance 或 verification_hint。
terms、bindings 用非空 refs 引用需求片段。bindings 的 target_id 仅可关联当前需求实际涉及的现有公开符号；无合适目标可留空。
保留边界、原文数值及精确文案。已有原文可判断时直接写出结果。只有无法确定且会改变交付行为时才在 questions 提问。"""

def contract_schema(docs, symbols, *, min_items=True):
    schema=deepcopy(CONTRACT)
    refs=list(dict.fromkeys(s["id"] for d in docs for s in d["segments"]))
    if not refs:
        raise WorkflowError("缺少可引用的原文片段；请提供需求或附件。")
    # Keep large documents within provider schema limits; validate every ID after generation.
    reference = {"type":"string","enum":refs} if len(refs)<=100 else STR
    for key in ("terms","bindings"):
        field = {**array(reference), "description":"至少一个原始需求片段 ID，取自 requirement_sources[].segments[].id。"}
        if min_items:
            field["minItems"] = 1
        schema["properties"][key]["items"]["properties"]["refs"] = field
    evidence = schema["properties"]["acceptance"]["items"]["properties"]["evidence"]
    evidence["items"]["properties"]["ref"] = reference
    if min_items:
        evidence["minItems"] = 1
    if 0<len(symbols)<=100:
        schema["properties"]["bindings"]["items"]["properties"]["target_id"]={"type":"string","enum":[s["id"] for s in symbols]}
    return schema


EXTRACT_GUIDE = """从所有原始需求提取明确要求和会影响行为的不同表述。requirements 每项含简洁 statement 及 evidence，
其中 ref 是原始片段 ID，quote 是该片段内连续的逐字引文。保留数值、顺序、适用范围和指定文案。
两种表述互不相容时分别摘录，先保留双方证据。相同要求可合并。没有原文依据的默认设定、岗位约束和实施建议不列为用户要求。"""

CHECK_GUIDE = """这是一个独立的冲突核对回合。请重读原始需求与公开约定，核对前一回合的摘录是否遗漏、歪解或擅自补充。
同一事项有不相容的要求时，在 questions 中写清双方表述和各自来源，提问让用户裁决；保留没有争议的验收项。
每个已摘录来源须出现在验收引文、术语或绑定的 refs，或在待澄清问题中用 [片段ID] 标明。核对每个来源的含义及边界。
无需用户决定的设计选择留给开发者；以原始来源为准，输出完整的最终合同。"""

MARKDOWN_GUIDE = """Markdown 的 chapter_line 指向本章的二级标题行，空值表示在二级标题之外。heading_path 按由外到内排列，
表示该片段所在的完整标题路径。结合各章正文和路径判断标题限定的对象、条件和适用范围，核对是否有跨章的同一事项。
同一功能的明确行为和另一章明确指向它的条件或例外，合并到同一验收项，分别引用两处正文，保留各自的标题路径，
在 verification_hint 中写出条件如何作用于该功能。其他独立的行为仍需各自验收。标题本身表达要求时也可引用标题原文。
归类用的宽泛标题不能单独确定范围。条件的对象若仍有多种合理解释，在 questions 的 question 中明确说出待确认的条件与候选范围，
在该问题的 evidence 中引用含糊规则及相关来源。未确认的条件只进入问题，保留不受它影响的明确行为。
验收项与问题的每条 evidence 同时逐字提供 ref、连续原文 quote 和该出处完整的 heading_path。无标题路径的出处用空数组。"""


class _SourceRefError(WorkflowError):
    """The coordinator returned an invalid reference to its public source material."""


def _check_refs(refs, known, field):
    problem = None
    if not isinstance(refs, list) or not refs:
        problem = "需要非空的原文片段 ID 数组"
    else:
        for index, ref in enumerate(refs):
            if not isinstance(ref, str) or ref not in known:
                problem = f"第 {index + 1} 项并非已提供的原文片段 ID"
                break
    if problem is not None:
        # Publish only positions and source IDs from intake. Unrecognized model output is untrusted.
        examples = [ref for ref in sorted(known) if len(ref) <= 80][:5]
        hint = "、".join(examples) if examples else "请在 requirement_sources[].segments[].id 中逐字选择"
        raise _SourceRefError(f"{field} {problem}。可用 ID（共 {len(known)} 个，至多列 5 个）：" + hint)


def _sources(docs):
    return {s["id"]: (d["name"], s) for d in docs for s in d["segments"]}


def _checked_evidence(evidence, sources, field):
    if not isinstance(evidence, list) or not all(isinstance(item, dict) for item in evidence):
        raise _SourceRefError(f"{field} 需要非空的原文引用数组。")
    refs = [item.get("ref") for item in evidence]
    _check_refs(refs, sources, field)
    for item in evidence:
        quote = item.get("quote")
        document, segment = sources[item["ref"]]
        text = segment["text"]
        if not isinstance(quote, str) or not quote.strip() or quote not in text:
            raise _SourceRefError(f"{field} 的每段引文必须是对应需求片段中的连续原文。")
        item["document"] = document
        path = segment.get("heading_path", [])
        if item.get("heading_path", []) != path:
            raise _SourceRefError(f"{field} 的完整标题路径必须逐字来自该引文所在片段的 heading_path。")
        if "start_line" in segment:
            prefix = text[:text.index(quote)]
            # Appending a character lets splitlines count a final line break in the prefix.
            start = segment["start_line"] + len((prefix + " ").splitlines()) - 1
            item["start_line"] = start
            item["end_line"] = start + len(quote.splitlines()) - 1
        else:
            item.pop("heading_path", None)
    return list(dict.fromkeys(refs)), "\n".join(item["quote"] for item in evidence)


def validate_contract(contract, docs, *, check_partial=False, pending_answers=()):
    known = {s["id"] for d in docs for s in d["segments"]}
    questions = contract["questions"]
    if not isinstance(questions, list) or not all(isinstance(q, str) and q.strip() for q in questions):
        raise WorkflowError("协调者返回的问题格式无效。")
    if questions and not check_partial:
        return
    acceptance = contract["acceptance"]
    if len(acceptance) > 36 or (not questions and (not contract["summary"].strip() or not acceptance)):
        raise WorkflowError("需求缺少可核验的验收条件。")
    ids = [a["id"] for a in acceptance]
    if any(not isinstance(n, str) or not n.strip() for n in ids) or len(set(ids)) != len(ids):
        raise WorkflowError("验收编号必须唯一。")
    used = set()
    for field in ("terms", "acceptance"):
        for index, row in enumerate(contract[field]):
            refs = row["refs"]
            _check_refs(refs, known, f"{field}[{index}].refs")
            used.update(refs)
            if any(not isinstance(value, str) or not value.strip() for key, value in row.items() if key not in {"refs", "evidence"}):
                raise WorkflowError("规格含空白术语或验收文字。")
    # The independent decision check accounts for superseded replies separately.
    used.update(pending_answers)
    if not questions and any(d["name"] != "主窗口" and not used.intersection(s["id"] for s in d["segments"]) for d in docs):
        raise WorkflowError("有附件未被需求规格引用；请核对需求来源。")


def _checked_contract(contract, docs, symbols, pending_answers=()):
    from semantics import validate_bindings
    result = deepcopy(contract)
    sources = _sources(docs)
    for index, row in enumerate(result["acceptance"]):
        row["refs"], row["check"] = _checked_evidence(row.get("evidence"), sources, f"acceptance[{index}].evidence")
        if not isinstance(row.get("verification_hint"), str) or not row["verification_hint"].strip():
            raise WorkflowError(f"acceptance[{index}].verification_hint 需要写明如何核验该行为。")
    validate_contract(result, docs, check_partial=True, pending_answers=pending_answers)
    known = sources.keys()
    for index, binding in enumerate(result["bindings"]):
        _check_refs(binding.get("refs"), known, f"bindings[{index}].refs")
        if isinstance(binding.get("refs"), list) and all(isinstance(r, str) for r in binding["refs"]):
            binding["refs"] = list(dict.fromkeys(binding["refs"]))
    validate_bindings(result["bindings"], symbols, docs)
    return result


def _classic(call, payload, schema, validate):
    return call("contract", payload, schema, validate)


def _extract_check(call, payload, schema, validate):
    docs = payload["requirement_sources"]
    source = {s["id"]: s["text"] for d in docs for s in d["segments"]}
    reference = {"type": "string", "enum": list(source)} if len(source) <= 100 else STR
    extraction_schema = obj({"requirements": array(obj({"statement": STR, "evidence": array(obj({"ref": reference, "quote": STR}))}))})

    def check_extraction(result):
        covered = set()
        requirements = result["requirements"]
        if not requirements:
            raise WorkflowError("摘录须至少包含一条带来源的需求或有待澄清的原话。")
        for row in requirements:
            if not row["statement"].strip() or not row["evidence"]:
                raise WorkflowError("每条需求摘录须给出表述和逐字引用。")
            for item in row["evidence"]:
                ref, quote = item["ref"], item["quote"]
                if ref not in source or not quote.strip() or quote not in source[ref]:
                    raise WorkflowError("引用须为对应原始片段中的连续原文，ref 和引文均需核对。")
                covered.add(ref)
        missing_docs = [d["name"] for d in docs if not covered.intersection(s["id"] for s in d["segments"])]
        if missing_docs:
            raise WorkflowError("摘录遗漏了需求来源：" + "、".join(missing_docs) + "。请核对全部资料。")
        return result

    extracted = call("extract", {**payload, "role_contract": EXTRACT_GUIDE}, extraction_schema, check_extraction)
    refs = {e["ref"] for row in extracted["requirements"] for e in row["evidence"]}

    def check_final(result):
        contract = validate(result)
        covered = {ref for key in ("acceptance", "terms", "bindings") for row in contract[key] for ref in row["refs"]}
        pending = {a["source_ref"] for a in payload.get("clarifications", [])}
        missing = {ref for ref in refs - covered - pending if not any("[" + ref + "]" in q for q in contract["questions"])}
        if missing:
            raise WorkflowError("最终合同或澄清问题遗漏了已摘录的来源：" + "、".join(sorted(missing)))
        return contract

    final_payload = {**payload, "role_contract": CHECK_GUIDE + "\n" + COORD_GUIDE, "extracted_requirements": extracted}
    return call("check_conflicts", final_payload, schema, check_final)


def _markdown_sections(call, payload, schema, validate):
    sources = _sources(payload["requirement_sources"])
    if not any("heading_path" in segment for _, segment in sources.values()):
        return _classic(call, payload, schema, validate)

    evidence = schema["properties"]["acceptance"]["items"]["properties"]["evidence"]
    fields = evidence["items"]["properties"]
    evidence["items"] = obj({**fields, "heading_path": array(STR)})
    schema["properties"]["questions"] = array(obj({"question": STR, "evidence": evidence}))

    def check(result):
        questions = []
        for index, row in enumerate(deepcopy(result["questions"])):
            if not row["question"].strip():
                raise WorkflowError("澄清问题须写明用户需要决定的事项。")
            _checked_evidence(row["evidence"], sources, f"questions[{index}].evidence")
            citations = "；".join(f"「{item['quote']}」[{item['ref']}]" for item in row["evidence"])
            questions.append(f"{row['question'].strip()}（{citations}）")
        return validate({**result, "questions": questions})

    return call("contract", {**payload, "role_contract": COORD_GUIDE + "\n" + MARKDOWN_GUIDE}, schema, check)


DEFAULT_STRATEGY = "classic-v1"
MARKDOWN_SECTIONS = "markdown-sections-v1"
STRATEGIES = {
    "classic-v1": {"version": 1, "stages": ("contract",), "run": _classic},
    "extract-check-v1": {"version": 1, "stages": ("extract", "check_conflicts"), "run": _extract_check},
    MARKDOWN_SECTIONS: {"version": 1, "stages": ("contract",), "run": _markdown_sections},
}


def resolve_strategy(value):
    if not isinstance(value, str) or value not in STRATEGIES:
        raise WorkflowError("未知协调者实现，可选 " + "、".join(STRATEGIES) + "。")
    return value


def describe_strategy(value):
    name = resolve_strategy(value)
    implementation = STRATEGIES[name]
    return {"strategy": name, "version": implementation["version"], "stages": list(implementation["stages"])}


def configured_strategy(config):
    return resolve_strategy(config.get("coordinator_strategy", DEFAULT_STRATEGY))


def contract_input(docs, standards, plan, symbols):
    return {"role_contract": COORD_GUIDE, "requirement_sources": docs, "standards": standards,
               "project": {**{k: plan[k] for k in ("kind", "profile", "modules", "evidence")}, "public_symbols": symbols,
                           **({"architecture": plan["architecture"]} if "architecture" in plan else {})}}


def prepare_contract(rooms, docs, standards, plan, symbols, *, strategy=DEFAULT_STRATEGY, trace=None,
                     clarifications=None, change_report=None):
    name = resolve_strategy(strategy)
    audit = {} if trace is None else trace
    implementation = STRATEGIES[name]
    audit.update(strategy=name, version=implementation["version"], stages=[])
    payload = contract_input(docs, standards, plan, symbols)
    if change_report is not None:
        payload["change_report"] = change_report
        payload["role_contract"] += (
            "\nchange_report 是测试岗关于旧实现与旧测试的事实和意见。请独立根据本次原文决定。"
            "明确的新要求与旧行为不同属于有意变更，直接写进 test 验收项，逐字引用包含条件、操作和结果的完整句子。"
            "在 verification_hint 说明何时保留原行为、何时需要更新旧预期。"
            "如果本次要求改变行为但缺少可决定结果的条件，在 questions 中用一个具体问题请用户决定。"
            "只保留不受影响的验收项，不沿用旧值填空。历史材料与测试岗的猜测都不能授权业务决定。")
    if clarifications:
        payload["clarifications"] = clarifications
    meter = getattr(rooms, "meter", None)
    if meter is not None and (clarifications or meter.raw.get("history")):
        audit["meter_offset"] = len(meter.raw["calls"]) - len(rooms.calls)

    def call(stage, materials, schema, validate):
        if clarifications and stage != "check_decisions":
            materials = {**materials, "role_contract": materials["role_contract"] +
                "\nclarifications 关联原问题和用户答复。每条有效行为决定应由可执行 test 验收项逐字引用 source_ref 指向的答复及相关原文。"
                "纯术语解释在 terms 引用。明确被后续答复完整替代的旧决定不再引用。保留未受影响的原有要求。仅在还有实际歧义时继续提问。"}
        for attempt in (1, 2):
            index = len(rooms.calls)
            record = {"name": stage, "attempt": attempt, "input_sha256": sha(canonical(materials)), "status": "started"}
            audit["stages"].append(record)
            try:
                response = rooms.call("coordinator", materials, schema)
            except Exception:
                record["status"] = "failed"
                raise
            finally:
                if len(rooms.calls) > index:
                    # Transport retries are distinct calls. Validate the actual responding attempt.
                    record["model_call_index"] = len(rooms.calls) - 1
            record["output_sha256"] = sha(canonical(response))
            try:
                checked = validate(response)
            except WorkflowError as exc:
                record["status"] = "invalid"
                if isinstance(exc, _SourceRefError):
                    record["issue"] = "invalid_source_ref"
                if isinstance(exc, DecisionMismatch):
                    record["issue"] = "decision_mismatch"
                    raise
                if attempt == 2:
                    raise
                materials = {**materials, "format_feedback": str(exc) + " 请依据同一组资料重新生成。原文 ID 和目标 ID 必须逐字从输入选择。"}
                continue
            else:
                record["status"] = "accepted"
                return checked
            finally:
                meter = getattr(rooms, "meter", None)
                if meter is not None:
                    meter.record_contract(audit)

    def validate(result):
        pending = {a["source_ref"] for a in clarifications or ()}
        return _checked_contract(result, docs, symbols, pending)
    model = getattr(rooms, "role_map", {}).get("coordinator", {}).get("model", "")
    # OpenAI fine-tuned models do not support array length constraints; runtime validation remains the same.
    schema = contract_schema(docs, symbols, min_items=not model.startswith("ft:"))
    contract = implementation["run"](call, payload, schema, validate)
    if clarifications and not contract["questions"]:
        contract["decisions"] = review_answers(call, docs, clarifications, contract)
    audit["contract_sha256"] = sha(canonical(contract))
    return contract
