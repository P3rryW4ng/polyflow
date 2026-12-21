"""Confirm one missing legacy call without treating a type declaration as a runtime guarantee."""
import json

import business_diagnosis
from common import STR, WorkflowError, array, canonical, obj, sha
from typescript_history import legacy_tag
from typescript_trace import require


def schema(base, *, tester=False):
    row = dict(function=STR, arguments_json=STR, expected=STR, quote=STR, acceptance=STR, reason=STR)
    if tester:
        row["action"] = dict(type="string", enum=["add", "keep"])
    return obj(dict(base["properties"], compatibility=array(obj(row))))


GUIDE = """
另外独立核对需求中明示要保留、却不在 inputs 声明域中的旧调用。只将有原文依据的这种例外
列在 compatibility，不能塞入常规变更、outputs 或 add；没有则填空数组。不要猜测输入或引用。
function 写共享业务函数，arguments_json 用严格 JSON 数组字符串表达完整实参，保留类型与位置。
expected 是应保留的完整文案。quote 逐字引用 request_segments 中支持该行为的完整原句，acceptance 填对应验收编号。
reason 简要说明源码、已声明输入与此例外的关系。旧调用在声明域外本身不构成疑问。
"""
TEST_GUIDE = GUIDE + """对每条例外独立比对 history 的完整实参与受测入口，有精确保护填 keep，
缺失填 add。reason 要说明现有断言能否保护该调用。不得把同文案的其他输入当成覆盖。"""


def _case(core, row):
    try:
        args = json.loads(row["arguments_json"])
    except (ValueError, TypeError, RecursionError) as exc:
        raise WorkflowError("兼容调用参数无法解析。") from exc
    require(isinstance(args, list) and args.count(None) == 1
            and all(v is None or type(v) in (str, bool) for v in args)
            and row["function"] == core["function"] and row["reason"].strip(),
            "兼容调用缺少可核对的核心函数、实参或依据。")
    return dict(file=core["file"], function=core["function"], args=args, expected=row["expected"])


def qualify(preview, history, contract, requirements, scope, proposal):
    """Both roles must infer the same rule. Neither sees the other's proposed answer."""
    left, right = scope["compatibility"], proposal["compatibility"]
    if not left and not right:
        require(not business_diagnosis.null_sentences(requirements),
                "原文涉及声明域外输入，尚未得到可核实的兼容判断。")
        return
    require(len(left) == len(right) == 1, "声明域外的兼容规则缺失、不唯一或岗位判断不一致。")
    a, b = left[0], right[0]
    core = preview["layers"][-1]
    case = _case(core, b)
    require(canonical(case) == canonical(_case(core, a)) and business_diagnosis.matches_preview(case, preview),
            "两岗兼容判断不一致，或不能唯一定位变化的区分参数。")
    index = case["args"].index(None)
    require(all(type(r["core_args"][index]) is str for r in preview["changes"]),
            "只支持缺失一个字符串枚举参数的兼容调用。")
    for row in (a, b):
        source = dict(acceptance=[c for c in contract["acceptance"] if c["id"] == row["acceptance"]])
        require(all(t.strip() and t.isprintable() and len(t) <= 480
                    for t in (row["expected"], row["reason"], row["quote"]))
                and business_diagnosis.preservation_rule(requirements, source, preview, case, row["quote"], row["expected"]),
                "兼容保留规则缺少唯一原文、验收依据或明确预期。")
    tag = legacy_tag(case["args"])
    hits = [r for r in history.values() if r["entry"] == core["file"] and r["input"] == tag]
    require(b["action"] == ("keep" if hits else "add") and all(
        r["expected"] == case["expected"] and canonical(r["args"]) == canonical(case["args"]) for r in hits),
        "测试岗对兼容缺口的判断与历史断言不一致。")
    if not hits:
        require(any(r["entry"] == core["file"] for r in history.values()), "兼容用例没有可安全追加的核心测试文件。")
        require(sum(preview["counts"].values()) < 96, "兼容用例超出预览容量。")
        preview["counts"]["add"] += 1
    preview["compatibility"] = dict(case=case, input=tag, scope=a, assessment=b)


def compile_sources(runner, files, out):
    import copy_typecheck
    if not copy_typecheck.enabled(files):
        return None
    folder = out/"typecheck"
    folder.mkdir()
    receipt = copy_typecheck.run(runner, files, folder)
    require(receipt["status"] == "passed" and copy_typecheck.verify(files, folder, receipt),
            "兼容验证的生产源码未通过严格编译，停止送审。")
    return receipt


def verify(folder, evidence):
    """Bind each diagnosis to the exact suite and source that produced it, even on replay."""
    from archive_job import _data, _json
    from preflight_probe import verify as verify_probe
    summary = evidence["confirmed_plan"]["compatibility"]
    guard = evidence["preflight"]
    gap = guard["gap"]
    case = gap["case"]
    first = guard["probe"]
    repaired = first["status"] == "code"
    rows = [r for r in evidence["tests"] if r.get("compatibility")]
    require(rows and all(r["entry"] == case["file"] and r["function"] == case["function"]
                         and canonical(r["args"]) == canonical(case["args"])
                         and r["expected"] == case["expected"] and r["action"] == summary["action"]
                         for r in rows)
            and summary == dict(case=case, action=gap["assessment"]["action"],
                                initial=first["actual"], repaired=repaired)
            and not first["retry"] and repaired == ("retry" in guard) == ("rejected" in guard),
            "兼容用例与实际断言或原单返工记录不一致。")

    def bind(probe, candidate, compiler, path):
        observed = probe["observed"]
        require(verify_probe(folder, probe) and canonical(case) == canonical(probe["case"])
                and observed["candidate"]["snapshot_sha256"] == candidate["snapshot_sha256"]
                and observed["control"]["snapshot_sha256"] == evidence["baseline"]["snapshot_sha256"],
                "兼容对照记录与实测版本不一致。")
        if compiler is not None:
            require(compiler["snapshot_sha256"] == candidate["snapshot_sha256"]
                    and compiler["status"] == "passed" and _json(path/"typecheck/typecheck.json") == compiler
                    and sha(_data(path/"typecheck/typecheck.log")) == compiler["log_sha256"],
                    "兼容回归的严格编译凭据无效。")

    if repaired:
        failed = guard["rejected"]
        path = folder/"rejected"
        require(guard["retry"]["retry"] and failed == _json(path/"evidence.json")
                and failed["deliveries"]["tester"] == evidence["deliveries"]["tester"]
                and failed["candidate"]["snapshot_sha256"] != evidence["candidate"]["snapshot_sha256"]
                and failed["candidate"]["failures"] == failed["individual_after"]["failures"] == 1
                and failed["domain"]["status"] == "passed", "首版失败记录或冻结测试不一致。")
        bind(first, failed["candidate"], failed["typecheck"], path)
    final = guard.get("retry", first)
    require(final["status"] == "passed", "兼容用例未通过，停止送审。")
    bind(final, evidence["candidate"], guard["typecheck"], folder)
