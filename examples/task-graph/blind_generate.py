"""Freeze independent generators. No reference mutants or supplement files are inputs."""
import argparse
from difflib import SequenceMatcher
from pathlib import Path
import tempfile
from time import monotonic_ns

from live_plan import MODELS, digest, engine
from common import HERE, STR, WorkflowError, array, blobs, obj, read, save, sha, snapshot_digest, text_files
from mutations import load_pair
import provider_codex
from providers import check_shape

LIMIT = 8
RISK = """你是独立的测试风险分析员。只根据本次收到的原需求、验收条款、变更前后源码和既有测试判断哪些改动值得做变异测试。
优先考虑实际开发中会发生、单凭通用语法替换难以覆盖的不同语义错误。按风险排序，最多提出八个，缺少依据就少提或不提。
每项只在一个变更文件模拟一种错误，给出完整可运行的文件正文、操作名称及对应验收编号和可验证的影响。保持接口，不改测试，不增加需求。
可以保留已有导入。禁止文件或网络操作、新依赖、动态执行、故意抛异常、读取测试或环境。只输出指定格式。"""
SCHEMA = obj(dict(assessment=STR, samples=array(obj(dict(path=STR, content=STR, operator=STR, reason=STR)))))


def prepare(root, out):
    groups, _, plan = load_pair(root)
    inputs = read(root/"inputs.json")
    code = groups["serial"]["code"]
    base = blobs(root/"project", inputs["base"], code)
    existing = groups["serial"]["tests"]
    common = [p for p, v in existing.items() if groups["parallel"]["tests"].get(p) == v]
    docs = dict(request=inputs["request"], contract=engine._contract(plan["split"]),
                original=text_files(base, base), candidate=text_files(code, code),
                existing_tests=text_files(existing, common))
    changed = {}
    for path, body in docs["candidate"].items():
        lines = body.splitlines()
        matcher = SequenceMatcher(None, docs["original"][path].splitlines(), lines, autojunk=False)
        changed[path] = sorted({i for op, _, _, start, end in matcher.get_opcodes()
                                if op != "equal" for i in range(start+1, end+1)})
    out.mkdir(mode=0o700)
    save(out/"public.json", docs)
    save(out/"coordinates.json", changed)
    save(out/"settings.json", dict(source=snapshot_digest(code), limit=LIMIT,
         tests={k:snapshot_digest(v["tests"]) for k,v in groups.items()},
         public=digest(docs), coordinates=digest(changed), risk_prompt=RISK, model=MODELS["reviewer"],
         design="B = syntax, C = B + independent risk proposals. One supplement per uncovered suite."))
    print(digest(docs), common, changed)


def propose(out, mode, *, complete_tests=None, suite=None):
    spec = read(out/"settings.json")
    docs = read(out/"public.json")
    changed = read(out/"coordinates.json")
    if (spec["public"] != digest(docs) or spec["coordinates"] != digest(changed)
            or spec["risk_prompt"] != RISK or spec["limit"] != LIMIT):
        raise WorkflowError("冻结输入已变化。")
    instruction = RISK
    limit = LIMIT
    folder = out/mode
    if complete_tests is not None:
        if mode != "risk" or suite not in ("serial","parallel"):
            raise WorkflowError("补充实验仅允许本组的已测原用例。")
        if snapshot_digest(complete_tests) != spec["tests"][suite]:
            raise WorkflowError("原测试已经变化。")
        docs["existing_tests"] = text_files(complete_tests,complete_tests)
        limit = 3
        instruction = RISK.replace("最多提出八个", "最多提出三个") + """
本轮是测试充分性分析。你已获得本组完整原测试。请逐条检查测试实际断言了什么。
只提出现有整组测试可能全部通过、但确实违反了验收条款的实现，说明预期为什么会漏检。没有依据时返回空数组。"""
        folder = out/"challenge"/suite
    folder.mkdir()
    save(folder/"documents.json", docs)
    save(folder/"instructions.json", dict(instructions=instruction if mode=="risk" else None, limit=limit))
    started = monotonic_ns()
    receipt = dict(calls=0, tokens=0, public=digest(docs))
    try:
        if mode == "syntax":
            from ast_mutants import generate
            proposals = generate(docs["candidate"], {k:set(v) for k,v in changed.items()}, LIMIT)
            response = dict(assessment="AST", samples=proposals)
        else:
            receipt.update(calls=1, tokens=None)
            with tempfile.TemporaryDirectory(prefix="polyflow-risk-") as tmp:
                response, meta = provider_codex.execute(str(Path(tmp).resolve()), spec["model"],
                    "risk", docs, SCHEMA, instruction)
            receipt.update(model=meta["model"], thread_sha256=sha(meta["thread_id"].encode()),
                           environment_access=meta["environment_access"], mcp=meta["reachable_mcp_services"],
                           usage=meta["usage"], tokens=meta["usage"]["total_tokens"],
                           inputs=meta["input_documents"], effort=meta["reasoning_effort"])
            if receipt["mcp"] or receipt["environment_access"] or receipt["model"] != spec["model"]:
                raise WorkflowError("风险岗隔离或模型核对失败。")
        if not check_shape(SCHEMA,response) or len(response["samples"]) > limit:
            raise WorkflowError("生成结果不符合预先登记的结构或数量。")
        save(folder/"proposals.json", response)
        receipt.update(generated=len(response["samples"]), frozen=digest(response))
    except Exception as exc:
        if getattr(exc, "usage", None):
            receipt.update(usage=exc.usage, tokens=exc.usage["total_tokens"])
        raise
    finally:
        receipt["elapsed_ms"] = (monotonic_ns()-started)/1e6
        save(folder/"receipt.json", receipt)
        print(mode, receipt)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("root",type=Path)
    p.add_argument("out",type=Path)
    p.add_argument("stage",choices=("prepare","syntax","risk","challenge"))
    a = p.parse_args()
    root, out = a.root.resolve(strict=True), a.out.resolve()
    if out.is_relative_to(root) or out.is_relative_to(HERE):
        raise WorkflowError("请使用独立实验目录。")
    if a.stage == "prepare":
        prepare(root,out)
    elif a.stage == "challenge":
        if not (out/"scan/primary.json").is_file():
            raise WorkflowError("须先冻结首轮结果。")
        (out/"challenge").mkdir()
        groups, _, _ = load_pair(root)
        for mode, group in groups.items():
            propose(out,"risk",complete_tests=group["tests"],suite=mode)
    else:
        propose(out,a.stage)
