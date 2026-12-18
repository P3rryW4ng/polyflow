"""A paired tester experiment. Only the SHA-256 of the unseen exam enters this phase."""
import argparse
from copy import deepcopy
from pathlib import Path
import re

from blind_supplement import make_request
from blind_scan import qualify
from common import HERE, WorkflowError, read, save, sha, snapshot_digest
from live_plan import MODELS, digest, engine
from mutation_testing import measure
from mutations import MODES, load_pair, shipping_faults
from role_strategies import DEFAULT, resolve
from strengthen import ask

NEW = "generalize-v1"
# Counterbalance which strategy goes first. Never select a response by score.
ORDER = (("serial", DEFAULT), ("serial", NEW), ("parallel", NEW), ("parallel", DEFAULT))


def seed(code):
    fault, = [f for f in shipping_faults(code) if f.key == "listing_three"]
    return fault


def prepare(root, out, exam_sha, *, order=ORDER, strategies=(DEFAULT, NEW)):
    if not re.fullmatch(r"[0-9a-f]{64}",exam_sha) or out.is_relative_to(root) or out.is_relative_to(HERE):
        raise WorkflowError("须提供预先封存的新题摘要和独立实验目录。")
    groups, config, plan = load_pair(root)
    standards = dict(user=(HERE/"standards.md").read_text(),project={},machine_rules=engine.load_policy(config))
    if digest(standards) != read(root/"inputs.json")["standards_sha256"]:
        raise WorkflowError("团队标准已改变。")
    code = groups["serial"]["code"]
    gap = seed(code)
    out.mkdir(mode=0o700)
    valid, audit = qualify(code,{gap.key:dict(path=gap.path, operator=gap.key, content=gap.body.decode(),
                                             reason=gap.behavior)},out/"seed")
    if valid != [gap]:
        raise WorkflowError("给定的漏检无法独立复现。")
    contract = engine._contract(plan["split"])
    inputs = {}
    for mode, group in groups.items():
        before = measure(code,group["tests"],[gap],out/"seed"/mode)
        if before["missed"] != [gap.key]:
            raise WorkflowError("原测试未漏掉同一个样本。")
        request = make_request(group,contract,standards,[gap],audit)
        # Identical material for both strategies. Other requirements are optional
        # context, not additional mandatory tests or a list of expected answers.
        request["related_acceptance"] = [c for c in contract["acceptance"]
                                         if c["id"] != gap.acceptance_id and c["verification"] == "test"]
        request["role_contract"] += (
            "\ncontract 中的漏项必须验证。related_acceptance 是同一需求的其余公开条款，"
            "可以引用其中的编号，是否需要增加用例由你判断。")
        inputs[mode] = request
        save(out/mode/"shared.json",request)
    settings = dict(exam_sha256=exam_sha, model=MODELS["tester"], order=order, source=snapshot_digest(code),
                    original_tests={k:snapshot_digest(g["tests"]) for k,g in groups.items()},
                    accepted_seed=audit, requests={mode:digest(req) for mode,req in inputs.items()},
                    strategy_guidance={key:resolve("tester",key).guidance("") for key in strategies},
                    private_tester_sha256=config["role_notes"]["sha256"]["tester"])
    save(out/"design.json",settings)
    return inputs, groups, config


def dispatch(root, folder, group, config, request, strategy, threads, **options):
    active = deepcopy(config)
    active["roles"]["tester"]["strategy"] = strategy
    ask(root,folder,group,active,request,**options)
    row = read(folder/"receipt.json")
    call, = row["calls"]
    usage = row["usage"]["roles"]["tester"]
    if (call["role"]!="tester" or call["strategy"]!=strategy or call["model"]!=MODELS["tester"]
            or call["foreign_markers"] or call.get("reachable_mcp_services")!=0
            or not call.get("thread_sha256") or call["thread_sha256"] in threads
            or usage["calls"]!=1 or usage["missing_usage_calls"] or row["status"]!="passed"
            or row["request_sha256"]!=digest(request)):
        raise WorkflowError("测试岗身份、投递材料、用量或上下文异常。")
    threads.add(call["thread_sha256"])
    return usage


def run(root, out, exam_sha):
    inputs, groups, config = prepare(root,out,exam_sha)
    threads = set()
    for mode, strategy in ORDER:
        usage = dispatch(root,out/mode/strategy,groups[mode],config,inputs[mode],strategy,threads)
        print(mode,strategy,usage["elapsed_ms"],usage["total_tokens"])
    save(out/"seal.json",manifest(out))


def manifest(out):
    return {str(p.relative_to(out)):sha(p.read_bytes()) for p in sorted(out.rglob("*"))
            if p.is_file() and p!=out/"seal.json"}


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root",type=Path)
    parser.add_argument("out",type=Path)
    parser.add_argument("exam_sha256")
    args=parser.parse_args()
    run(args.root.resolve(strict=True),args.out.resolve(),args.exam_sha256)
