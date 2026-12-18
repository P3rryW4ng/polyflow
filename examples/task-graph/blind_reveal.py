"""After sealing all outputs, cross-score the holdout and clean controls offline."""
import argparse
from pathlib import Path
import tempfile

from blind_supplement import (MODES, REF, additions, challenge, digest, generated, load_pair,
                              qualify, read, repeat, save, sha, snapshot_digest, WorkflowError)
from common import materialize
from mutation_testing import checked_cases, measure, Mutation
from mutations import protocol, shipping_faults
from project import run_checks


def controls(code):
    yield "unchanged",code
    for name, template in (
        ("alias",'from .label import render as text\n\ndef render(days):\n    return "@@" + text(days)\n'),
        ("concat",'from . import label\n\ndef render(days):\n    return "@@" + label.render(days)\n'),
        ("variable",'from . import label\n\ndef render(days):\n    text = label.render(days)\n    return f"@@{text}"\n'),
        ("helper",'from . import label\n\ndef prefix(text):\n    return "@@" + text\n\ndef render(days):\n    return prefix(label.render(days))\n')):
        changed = code.copy()
        for page, prefix in (("listing","列表｜"),("detail","详情｜")):
            changed["src/dispatch/"+page+".py"] = (template.replace("@@",prefix).encode(),False)
        yield name, changed


def false_alarms(code, tests, expected, folder):
    rows = {}
    for name, source in controls(code):
        with tempfile.TemporaryDirectory() as tmp:
            materialize(Path(tmp), {**source, **tests})
            result = run_checks(Path(tmp),"python-unittest",folder/name,record_assertions=True)
        _, failures = checked_cases(folder/name,result,tests,set(map(tuple,expected)))
        rows[name] = dict(production=snapshot_digest(source), failures=failures)
    return rows


def matches(reference, audit):
    valid = {k:v for k,v in audit.items() if v["status"]=="valid"}
    def identity(item, field):
        return item["path"], digest(item[field])
    def match(field):
        return {k:[n for n,v in valid.items() if identity(v,field)==identity(ref,field)]
                for k,ref in reference.items()}
    return dict(proposals=len(audit), valid=len(valid),
                behaviors=len({identity(v,"failures") for v in valid.values()}),
                traces=len({identity(v,"trace") for v in valid.values()}),
                same_failures=match("failures"), same_trace=match("trace"))


def augmented(folder, group):
    if not folder.is_dir():
        return group["tests"]
    request=read(folder/"request.json")
    response=read(folder/"response.json")
    receipt=read(folder/"receipt.json")
    if (receipt["status"]!="passed" or digest(request)!=receipt["request_sha256"]
            or digest(response)!=receipt["response_sha256"]):
        raise WorkflowError("补测内容与模型回执不一致。")
    extra,_=additions(response,request,group["project"],{**group["code"],**group["tests"]})
    return {**group["tests"],**extra}


def reveal(root, out, previous, dest):
    # All candidate and tester outputs must already exist. Never write to either input.
    sealed = read(out/"sealed.json")
    if sealed != {str(p.relative_to(out)):sha(p.read_bytes()) for p in sorted(out.rglob("*.json"))
                  if p != out/"sealed.json"}:
        raise WorkflowError("封存后实验数据发生变化。")
    groups,_,_=load_pair(root)
    source=groups["serial"]["code"]
    ref=shipping_faults(source)
    if protocol(groups,ref)!=read(previous/"protocol.json"):
        raise WorkflowError("盲样本和原测试未绑定到同一上轮实验。")
    if any(dest.is_relative_to(p) for p in (root,out,previous)):
        raise WorkflowError("请在原始记录外新建评分目录。")
    dest.mkdir(mode=0o700)
    reference={f.key:dict(path=f.path,operator=f.key,content=f.body.decode(),reason=f.behavior) for f in ref}
    checked, truth = qualify(source, reference, dest/"reference")
    if checked!=ref:
        raise WorkflowError("参考错误未得到独立验证。")
    save(dest/"reference.json", truth)
    arms = read(out/"scan/primary.json")["groups"]
    for mode in MODES:
        for name in arms["B"]["audit"]:
            if (arms["B"]["scores"][mode]["rows"].get(name,{}).get("failed") !=
                    arms["C"]["scores"][mode]["rows"].get(name,{}).get("failed")):
                raise WorkflowError("两组共用样本的检出结果不一致。")
    pools={"B":arms["B"]["audit"],"C":arms["C"]["audit"]}
    proposals=generated(out)
    for mode in MODES:
        folder=out/"supplements/challenge"/mode
        audit=read(folder/"eligibility.json")["audit"]
        pools[mode] = {mode+"_"+k:v for k,v in audit.items()}
        proposals.update({mode+"_"+k:p for k,p in challenge(out,mode).items()})
    summary={k:matches(truth,audit) for k,audit in pools.items()}
    pool={**pools["C"],**pools["serial"],**pools["parallel"]}
    extra=[Mutation(k,p["path"],p["content"].encode(),REF[Path(p["path"]).stem],p["reason"])
           for k,p in proposals.items() if pool[k]["status"]=="valid"]
    results={}
    for mode,group in groups.items():
        suites={"original":group["tests"],"A":augmented(previous/mode/"tester",group)}
        for arm in ("B","C","challenge"):
            folder=out/"supplements"/arm/mode
            sealed_result=read(folder/"frozen.json")
            if bool(sealed_result["calls"]) != (folder/"tester").is_dir():
                raise WorkflowError("缺少补测回执。")
            suites[arm]=augmented(folder/"tester",group)
        results[mode]={}
        seen = {}
        for name, tests in suites.items():
            key=snapshot_digest(tests)
            if key in seen:
                results[mode][name]=dict(**results[mode][seen[key]],reuse=seen[key])
                continue
            seen[key]=name
            folder=dest/mode/name
            row=repeat(source,tests,ref,folder/"holdout")
            union=measure(source,tests,extra,folder/"union")
            controls_run=false_alarms(source,tests,row["cases"],folder/"controls")
            old = read(previous/"after/comparison.json")["groups"][mode]["measures"]
            if name in ("original","A"):
                earlier=old["before" if name=="original" else "after"]
                if row["missed"]!=earlier["missed"] or key!=earlier["tests_sha256"]:
                    raise WorkflowError("上轮对照未能复现。")
            results[mode][name]=dict(tests=key, methods=len(row["cases"]), missed=row["missed"],
                detected=row["detected"], elapsed_ms=row["elapsed_ms"], union_missed=union["missed"],
                union_count=union["count"], alarms=sum(bool(v["failures"]) for v in controls_run.values()),
                controls=controls_run)
            print(mode,name,row["detected"],row["missed"],union["missed"],results[mode][name]["alarms"])
    save(dest/"scores.json",dict(holdout=digest(reference),seal=digest(sealed),generation=summary,results=results))


if __name__ == "__main__":
    p=argparse.ArgumentParser(description=__doc__)
    for name in ("root","out","previous","dest"):
        p.add_argument(name,type=Path)
    a=p.parse_args()
    reveal(a.root.resolve(strict=True),a.out.resolve(strict=True),a.previous.resolve(strict=True),a.dest.resolve())
