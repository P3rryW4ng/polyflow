"""Counterfactuals for a failed exact-output assertion on a registered copy.

Only a documented, previously supported compatibility input can authorize a repair.
The test's expected value is a hypothesis, never the source of the requirement.
"""
import re

from archive_job import _json
from common import STR, canonical, obj, text_files
import copy_business
from typescript_trace import require


# Toggle source and test configuration independently. Reproduction duplicates the first run.
EXPERIMENTS = (("reproduction", "reproduce", False, False), ("control", "control", True, False),
               ("neutral", "neutral", False, True), ("reference", "reference", True, True))
SCHEMA = obj(dict(classification=dict(type="string", enum=["code", "test", "environment", "uncertain"]),
                  code=STR, file=STR, expected=STR, quote=STR, reason=STR))
GUIDE = """你是独立测试岗。常规回归与严格编译通过，但写回后的业务核对失败。只诊断，禁止给补丁。
根据确认需求和本次调用的实际参数，独立推导原本应返回的精确字符串 expected。
quote 逐字引用包含 null 和该文案的完整需求原句。不要把测试用例中的期望当作业务规则。
reproduction 为失败版重现，control 只恢复旧生产文件，neutral 只换成无插件的标准 Vitest 配置，
reference 为旧生产文件与标准配置。均用同一锁、同一输入与同一断言。比较 actual 而非只比较测试通过与否。
判断是本轮生产代码破坏原行为(code)、测试预期不符(test)、构建或测试配置影响输出(environment)
还是证据不足(uncertain)。若有多种解释，选 uncertain。code 字段固定填 business，file 为被测文件。
reason 用中文说明实际值、对照依据与应保留的规则，区别观察和推断。"""


def classify(observed):
    """Return a single supported explanation, or decline when two factors disagree."""
    first = observed["original_error"]
    repeat, control, neutral, reference = (observed[name] for name, *_ in EXPERIMENTS)
    rows = [first, repeat, control, neutral, reference]
    if (len({r["cwd"] for r in rows}) != len(rows)
            or any(r[k] != first[k] for r in rows for k in ("case", "lock_sha256", "command", "spec", "spec_sha256"))
            or [r["neutral"] for r in rows] != [False, False, False, True, True]
            or not (first["config_sha256"] == repeat["config_sha256"] == control["config_sha256"]
                    != neutral["config_sha256"] == reference["config_sha256"])
            or any(not (first[k] == repeat[k] == neutral[k] != control[k] == reference[k])
                   for k in ("snapshot_sha256", "source_sha256"))
            or first["status"] != "failed" or first["actual"] != repeat["actual"]
            or any(r["status"] != ("passed" if r["actual"] == r["case"]["expected"] else "failed")
                   for r in rows)):
        return "uncertain"
    new, old = repeat["actual"], reference["actual"]
    if first["case"]["expected"] != old:
        return "test" if all(r["actual"] == old for r in rows) else "uncertain"
    if control["actual"] == old and neutral["actual"] == new:
        return "code"
    if neutral["actual"] == old and control["actual"] in (new, old):
        return "environment"
    return "uncertain"


def matches_preview(case, preview):
    """One missing discriminant; all other typed arguments must match the approved rows."""
    args = case["args"]
    core = preview["layers"][-1]
    if (core["file"] != case["file"] or core["function"] != case["function"]
            or len(args) != len(preview["parameters"]) or args.count(None) != 1):
        return False
    index = args.index(None)
    variants = set()
    for change in preview["changes"]:
        row = list(change["core_args"])
        if len(row) != len(args):
            return False
        value, row[index] = row[index], None
        if canonical(row) == canonical(args) and value is not None:
            variants.add(canonical(value))
    return len(variants) >= 2


def confirmed(job, decision, observed):
    # Restrict automated work to a single explicit exception outside the declared TS domain.
    case = observed["original_error"]["case"]
    expected = observed["reference"]["actual"]
    if (decision["classification"] != classify(observed) or decision["classification"] == "uncertain"
            or decision["code"] != "business" or decision["file"] != case["file"]
            or decision["expected"] != expected or not expected or not decision["reason"].strip()
            or case["args"].count(None) != 1):
        return False
    contract = _json(job/"confirmed/artifacts/contract.json")
    preview = _json(job/"artifacts/impact-preview.json")
    if not matches_preview(case, preview):
        return False
    # Quoting an unrelated acceptance or selecting one of several conflicting clauses is unsafe.
    requirements = _json(job/"confirmed/artifacts/sources.json")
    return preservation_rule(requirements, contract, preview, case, decision["quote"], expected)


def null_sentences(requirements):
    """Keep the original segment identity. A clause cannot span two attachments or lines."""
    return [(segment, sentence.strip()) for doc in requirements for segment in doc["segments"]
            for sentence in re.split(r"[。！？\n]", segment["text"]) if re.search(r"\bnull\b", sentence, re.ASCII)]


def preservation_rule(requirements, contract, preview, case, citation, expected):
    """Use the same narrow preservation rule before and after copy."""
    sentences = null_sentences(requirements)
    if len(sentences) != 1:
        return False
    segment, sentence = sentences[0]
    quote = citation.strip().rstrip("。！？")
    # Only keep an explicit preservation instruction. A change, a negation or a second
    # proposed output needs clarification, even if a model picked the old value.
    quoted = re.findall(r'「[^」]*」|“[^”]*”|『[^』]*』|"[^"]*"', quote)
    names = preview["parameters"]
    named = [p for p in names if re.search(r"\b"+re.escape(p)+r"\b", quote, re.ASCII)]
    return (sentence == quote and len(quoted) == 1 and quoted[0][1:-1] == expected
            and (not named or named == [names[case["args"].index(None)]])
            and re.search(r"沿用|保留|仍显示|仍返回|保持|继续显示|继续返回", quote)
            and not re.search(r"改为|改成|变更|替换|禁止|不再|不得|不要|取消显示|不能", quote)
            and any(e["ref"] == segment["id"] and quote in e["quote"] and e["quote"] in segment["text"]
                    for row in contract["acceptance"] for e in row["evidence"]))


def diagnose(job, root, runner, rooms, failed, control, first):
    observed = {"original_error":first}
    for key, directory, prior, neutral in EXPERIMENTS:
        files = control if prior else failed
        run = copy_business.run(runner, files, root/directory, neutral=neutral)
        copy_business.verify(files, root/directory, run, neutral=neutral)
        observed[key] = run
    if classify(observed) == "uncertain":
        return dict(classification="uncertain", reason="未稳定复现，或源码、测试预期和运行配置有多重差异。")
    paths = [first["case"]["file"], copy_business.CONFIG]
    decision = rooms.call("tester", dict(contract=_json(job/"confirmed/artifacts/contract.json"),
        failed_source=text_files(failed, paths), control_source=text_files(control, paths[:1]),
        observed=observed, role_contract=GUIDE), SCHEMA)
    if not confirmed(job, decision, observed):
        return dict(classification="uncertain", reason="未能用同一条明确需求和对照实测共同确认原因。")
    return dict(decision, observed=observed)


def verify(job, root, finding, failed, control, first):
    observed = finding["observed"]
    require(observed["original_error"] == first and confirmed(job, finding, observed),
            "业务归因与原需求或复现实测不一致。")
    for key, directory, prior, neutral in EXPERIMENTS:
        copy_business.verify(control if prior else failed, root/directory, observed[key], neutral=neutral)
