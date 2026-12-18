"""Dispatch once per arm and suite with real gaps. No access to the holdout."""
import argparse
from dataclasses import replace
from pathlib import Path
from time import monotonic_ns

from blind_generate import digest, engine, load_pair, read, save, sha, snapshot_digest, WorkflowError
from blind_scan import generated, ORACLE, qualify, REF
from common import HERE
from mutation_testing import Mutation, additions, compare, tester_request
from mutations import MODES, repeat
from strengthen import ask
import workflow


def challenge(out, mode):
    folder = out/"challenge"/mode
    receipt = read(folder/"receipt.json")
    response = read(folder/"proposals.json")
    if digest(response) != receipt["frozen"] or digest(read(folder/"documents.json")) != receipt["public"]:
        raise WorkflowError("补充提案来源不符。")
    return {f"x{i}":v for i,v in enumerate(response["samples"],1)}


def baseline(out, arm, mode, group, dest):
    if arm == "challenge":
        items = challenge(out, mode)
        start = monotonic_ns()
        faults, audit = qualify(group["code"],items,dest/"qualification")
        pre_ms = (monotonic_ns()-start)/1e6
        save(dest/"eligibility.json",dict(audit=audit,precheck_ms=pre_ms))
        old = repeat(group["code"],group["tests"],faults,dest/"original") if faults else None
    else:
        items = generated(out)
        primary = read(out/"scan/primary.json")
        saved = primary["groups"][arm]
        if (saved != read(out/"scan"/arm/"receipt.json") or digest(items) != primary["proposals"]
                or primary["oracle"] != sha(ORACLE.read_bytes())):
            raise WorkflowError("主实验已变化。")
        audit = saved["audit"]
        old = saved["scores"].get(mode)
        faults = [Mutation(k,p["path"],p["content"].encode(),REF[Path(p["path"]).stem],p["reason"])
                  for k,p in items.items() if k in audit and audit[k]["status"] == "valid"]
    if old is not None and (snapshot_digest(group["tests"]) != old["tests_sha256"] or
                            snapshot_digest(group["code"]) != old["rows"]["clean"]["source_sha256"]):
        raise WorkflowError("原测试或生产代码不一致。")
    return old, audit, faults


def make_request(group, contract, standards, gaps, audit):
    # Derive all hints from observed behavior. Never send a mutation, reference answer or proposal prose.
    facets = dict(word="原有配送文案",output="完整输出",prefix="页面前缀",
                  call="调用公共接口时传入的天数",propagate="公共接口的输出变化能否体现在完整文案中")
    hints = []
    for gap in gaps:
        labels = []
        for failure in audit[gap.key]["failures"]:
            page, days, name = failure.split("_")
            labels.append(f"{page}，天数 {days}，核对{facets[name]}")
        hints.append(replace(gap, behavior="；".join(labels)))
    req = tester_request(group["tests"],contract,standards,group["project"],hints)
    req["role_contract"] = workflow.TEST_GUIDE + """
每条提示来自一次已确认的漏检。只新增一个 tests/test_*.py 文件，独立验证相应可观察行为。
沿用原有验收范围，不检查源码、实现细节或测试环境。每个测试须自行恢复环境。"""
    return req


def run_arm(root, out, groups, config, contract, standards, arm):
    for mode, group in groups.items():
        dest = out/"supplements"/arm/mode
        dest.mkdir(parents=True)
        old, audit, faults = baseline(out,arm,mode,group,dest)
        gaps = [f for f in faults if f.key in old["missed"]]
        result = dict(arm=arm, mode=mode, before=old, after=old, calls=0, recovered={})
        save(dest/"baseline.json",result)
        if gaps:
            request = make_request(group,contract,standards,gaps,audit)
            tester = dest/"tester"
            ask(root,tester,group,config,request)
            extra, registered = additions(read(tester/"response.json"),request,group["project"],
                                          {**group["code"],**group["tests"]})
            after = repeat(group["code"],{**group["tests"],**extra},faults,dest/"after")
            result.update(calls=1, after=after, recovered=compare(old,after,faults,extra,registered),
                          response=digest(read(tester/"response.json")))
        save(dest/"frozen.json",result)
        print(arm,mode,"missed",old["missed"] if old else None,
              "recovered",list(result["recovered"]),"calls",result["calls"])


def run(root,out):
    groups,config,plan = load_pair(root)
    standards = dict(user=(HERE/"standards.md").read_text(),project={},machine_rules=engine.load_policy(config))
    if digest(standards) != read(root/"inputs.json")["standards_sha256"]:
        raise WorkflowError("原标准已改变。")
    for arm in ("B","C","challenge"):
        run_arm(root,out,groups,config,engine._contract(plan["split"]),standards,arm)
    save(out/"sealed.json",{str(p.relative_to(out)):sha(p.read_bytes())
         for p in sorted(out.rglob("*.json")) if p.is_file()})


if __name__ == "__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("root",type=Path)
    p.add_argument("out",type=Path)
    args=p.parse_args()
    run(args.root.resolve(strict=True),args.out.resolve(strict=True))
