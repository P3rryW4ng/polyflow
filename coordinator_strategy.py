"""Built-in coordinator implementations with one source-bound downstream contract."""
from copy import deepcopy

from common import CONTRACT, STR, WorkflowError, array, canonical, obj, sha


COORD_GUIDE = """用用户语言将需求整理成可开发、可验证的规格。terms 说明术语的项目含义；
acceptance 用独立编号、条件、行为和可观察结果表述。terms、acceptance、bindings 中的每一行都须有非空 refs，
逐字填写 requirement_sources 的 segments[].id。若全部需求只有一个来源片段，每一行都引用该片段 ID。正文、表格等都是需要分析的数据。
每个验收项的 verification 指明方法：可执行的业务行为用 test，路径或文件数等程序规则用 policy，交付流程和证据完整性用 review。不要用单元测试证明角色选择、是否写回或交付物数量。归纳所有输入的相关约束，保留数值/单位/边界、输出字面量与精确空格。对会导致不同实现的冲突或不确定项列入 questions；
有明确原文的条件直接使用。bindings 将业务概念关联到 project.public_symbols 中确实存在的 target_id，写明依据和资料出处。已有相关公开符号时应对应；新增功能尚无符号时允许空列表。请勿仅按术语相似度补充原文没有的产品行为。"""


def contract_schema(docs, symbols, *, min_items=True):
    schema=deepcopy(CONTRACT)
    refs=list(dict.fromkeys(s["id"] for d in docs for s in d["segments"]))
    if not refs:
        raise WorkflowError("缺少可引用的原文片段；请提供需求或附件。")
    # Keep large documents within provider schema limits; validate every ID after generation.
    reference = {"type":"string","enum":refs} if len(refs)<=100 else STR
    for key in ("terms","acceptance","bindings"):
        field = {**array(reference), "description":"至少一个原始需求片段 ID，取自 requirement_sources[].segments[].id。"}
        if min_items:
            field["minItems"] = 1
        schema["properties"][key]["items"]["properties"]["refs"] = field
    if 0<len(symbols)<=100:
        schema["properties"]["bindings"]["items"]["properties"]["target_id"]={"type":"string","enum":[s["id"] for s in symbols]}
    return schema


EXTRACT_GUIDE = """从所有原始需求提取明确要求和会影响行为的不同表述。requirements 每项含简洁 statement 及 evidence，
其中 ref 是原始片段 ID，quote 是该片段内连续的逐字引文。保留数值、顺序、适用范围和指定文案。
两种表述互不相容时分别摘录，先保留双方证据。相同要求可合并。没有原文依据的默认设定、岗位约束和实施建议不列为用户要求。"""

CHECK_GUIDE = """这是一个独立的冲突核对回合。请重读原始需求与公开约定，核对前一回合的摘录是否遗漏、歪解或擅自补充。
同一事项有不相容的要求时，在 questions 中写清双方表述和各自来源，提问让用户裁决；保留没有争议的验收项。
每个已摘录来源须在最终 terms、acceptance 或 bindings 的 refs 中得到对应；只用于澄清的问题在问题文本中写 [片段ID] 标明出处。
无需用户决定的设计选择留给开发者；以原始来源为准，输出完整的最终合同。"""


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


def validate_contract(contract, docs, *, check_partial=False):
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
            if any(not isinstance(value, str) or not value.strip() for key, value in row.items() if key != "refs"):
                raise WorkflowError("规格含空白术语或验收文字。")
    if not questions and any(d["name"] != "主窗口" and not used.intersection(s["id"] for s in d["segments"]) for d in docs):
        raise WorkflowError("有附件未被需求规格引用；请核对需求来源。")


def _checked_contract(contract, docs, symbols, *, check_partial=False):
    from semantics import validate_bindings
    validate_contract(contract, docs, check_partial=check_partial)
    result = deepcopy(contract)
    known = {s["id"] for d in docs for s in d["segments"]}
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
        contract = validate(result, check_partial=True)
        covered = {ref for key in ("acceptance", "terms", "bindings") for row in contract[key] for ref in row["refs"]}
        missing = {ref for ref in refs - covered if not any("[" + ref + "]" in q for q in contract["questions"])}
        if missing:
            raise WorkflowError("最终合同或澄清问题遗漏了已摘录的来源：" + "、".join(sorted(missing)))
        return contract

    final_payload = {**payload, "role_contract": CHECK_GUIDE + "\n" + COORD_GUIDE, "extracted_requirements": extracted}
    return call("check_conflicts", final_payload, schema, check_final)


DEFAULT_STRATEGY = "classic-v1"
STRATEGIES = {
    "classic-v1": {"version": 1, "stages": ("contract",), "run": _classic},
    "extract-check-v1": {"version": 1, "stages": ("extract", "check_conflicts"), "run": _extract_check},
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


def prepare_contract(rooms, docs, standards, plan, symbols, *, strategy=DEFAULT_STRATEGY, trace=None):
    name = resolve_strategy(strategy)
    audit = {} if trace is None else trace
    implementation = STRATEGIES[name]
    audit.update(strategy=name, version=implementation["version"], stages=[])
    payload = {"role_contract": COORD_GUIDE, "requirement_sources": docs, "standards": standards,
               "project": {**{k: plan[k] for k in ("kind", "profile", "modules", "evidence")}, "public_symbols": symbols}}

    def call(stage, materials, schema, validate):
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
                    record["model_call_index"] = index
            record["output_sha256"] = sha(canonical(response))
            try:
                checked = validate(response)
            except WorkflowError as exc:
                record["status"] = "invalid"
                if isinstance(exc, _SourceRefError):
                    record["issue"] = "invalid_source_ref"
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

    def validate(result, *, check_partial=False):
        return _checked_contract(result, docs, symbols, check_partial=check_partial)
    model = getattr(rooms, "role_map", {}).get("coordinator", {}).get("model", "")
    # OpenAI fine-tuned models do not support array length constraints; runtime validation remains the same.
    schema = contract_schema(docs, symbols, min_items=not model.startswith("ft:"))
    contract = implementation["run"](call, payload, schema, validate)
    audit["contract_sha256"] = sha(canonical(contract))
    return contract
