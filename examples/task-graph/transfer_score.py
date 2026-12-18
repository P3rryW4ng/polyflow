"""Offline scoring for a sealed paired run. No model calls or mutable checkouts."""
import argparse
import ast
from pathlib import Path
import re

from transfer import (DEFAULT, NEW, MODES, WorkflowError, digest, load_pair, manifest,
                      read, save, seed, sha, snapshot_digest)
from blind_scan import ORACLE, REF
from mutation_testing import Mutation, additions, compare, measure
from mutations import repeat


def samples(exam, code, field, *, include_label=False):
    batch = []
    for item in exam[field]:
        path = item["path"]
        if path not in ("src/dispatch/listing.py", "src/dispatch/detail.py") and not (
                include_label and path == "src/dispatch/label.py"):
            raise WorkflowError("题目越过了页面范围。")
        body = item["content"]
        if len(body)>4096 or not re.fullmatch(r"[fc]\d+",item["key"]):
            raise WorkflowError("题目过长或编号无效。")
        tree = ast.parse(body)
        old = ast.parse(code[path][0])
        if (len(tree.body)!=2 or ast.dump(tree.body[0])!=ast.dump(old.body[0])
                or not isinstance(tree.body[1],ast.FunctionDef) or tree.body[1].name!="render"
                or ast.dump(tree.body[1].args)!=ast.dump(old.body[1].args)
                or tree.body[1].decorator_list or tree.body[1].returns):
            raise WorkflowError("题目改变了模块导入或公开接口。")
        for n in ast.walk(tree.body[1]):
            if (isinstance(n,(ast.Import,ast.ImportFrom,ast.Global,ast.Nonlocal,ast.Raise,ast.While))
                    or isinstance(n,ast.Name) and n.id.startswith("_")
                    or isinstance(n,ast.Attribute) and ast.unparse(n)!="label.render"
                    or isinstance(n,ast.Call) and ast.unparse(n.func)!="label.render"):
                raise WorkflowError("题目超出配送示例允许的调用范围。")
        batch.append(Mutation(item["key"],path,body.encode(),REF[Path(path).stem],item["description"]))
    return batch


def verify_exam(code, exam, dest, *, probe_extension=b""):
    faults = samples(exam,code,"faults")
    controls = samples(exam,code,"controls")
    days = [row["witness"] for row in exam["faults"]]
    if (len(days)!=12 or len(controls)!=4 or any(type(n) is not int or n<0 for n in days)
            or len({f.key for f in faults+controls})!=16):
        raise WorkflowError("题目数量、编号或验证输入无效。")
    # Exercise the unchanged independent probes at every witness. Only the
    # sandboxed grading process receives the extra inputs.
    probe = ORACLE.read_bytes() + b"\n" + probe_extension + (
        "for extra_day in " + repr(sorted(set(days)|{0,1,2,3,7})) + ":\n    probe(extra_day)\n").encode()
    oracle = {"tests/test_rule_oracle.py": (probe,False)}
    first = measure(code,oracle,faults+controls+[seed(code)],dest/"1")
    second = measure(code,oracle,faults+controls+[seed(code)],dest/"2")
    for name,item in first["rows"].items():
        if item["failed"]!=second["rows"][name]["failed"]:
            raise WorkflowError("见证行为不稳定。")
    if set(first["missed"])!={v.key for v in controls}:
        raise WorkflowError("独立判据未能区分错误与正确对照。")
    signatures = set()
    for fault,n in zip(faults,days):
        methods = tuple(sorted(c["method_name"] for c in first["rows"][fault.key]["failed"]))
        if not any(t.startswith(f"test_{Path(fault.path).stem}_{n}_") for t in methods):
            raise WorkflowError("给定输入没有暴露目标页面的错误。")
        signatures.add(methods)
    return faults,controls,len(signatures)


def restored(folder,group, *, expected_request=None):
    receipt=read(folder/"receipt.json")
    request=read(folder/"request.json")
    response=read(folder/"response.json")
    if expected_request is None:
        expected_request = read(folder.parent/"shared.json")
    if (request!=expected_request or digest(request)!=receipt["request_sha256"]
            or digest(response)!=receipt["response_sha256"]
            or sha((folder/"supplement.patch").read_bytes())!=receipt["patch_sha256"]):
        raise WorkflowError("输入、测试或回执已改变。")
    extra,registered=additions(response,request,group["project"],{**group["code"],**group["tests"]})
    if any((folder/"new-tests"/path).read_bytes()!=body for path,(body,_) in extra.items()):
        raise WorkflowError("已保存测试与投递内容不一致。")
    return extra,registered,receipt["usage"]["roles"]["tester"]


def score(root,out,exam_file,dest, *, arms=(DEFAULT, NEW), restore=restored, qualify=verify_exam):
    if any(dest.is_relative_to(p) for p in (out,root,exam_file.parent)):
        raise WorkflowError("评分须使用全新独立目录。")
    if read(out/"seal.json")!=manifest(out):
        raise WorkflowError("补测封存后有变化。")
    design=read(out/"design.json")
    if sha(exam_file.read_bytes())!=design["exam_sha256"]:
        raise WorkflowError("盲题摘要不匹配。")
    groups,_,_=load_pair(root)
    code=groups["serial"]["code"]
    if (snapshot_digest(code)!=design["source"] or
            any(snapshot_digest(g["tests"])!=design["original_tests"][k] for k,g in groups.items())):
        raise WorkflowError("原项目或测试有变化。")
    dest.mkdir(mode=0o700)
    faults,controls,distinct=qualify(code,read(exam_file),dest/"qualification")
    report=dict(holdout=design["exam_sha256"],seal=digest(manifest(out)),distinct=distinct,groups={})
    for mode in MODES:
        group=groups[mode]
        scores=report["groups"][mode]={}
        for key in ("original", *arms):
            folder=dest/mode/key
            extra,registered,usage=({}, {}, {"elapsed_ms":0,"total_tokens":0})
            if key!="original":
                extra,registered,usage=restore(out/mode/key,group)
            tests={**group["tests"],**extra}
            run=repeat(code,tests,faults,folder/"exam")
            valid=measure(code,tests,controls,folder/"controls")
            known=measure(code,tests,[seed(code)],folder/"seed")
            if run["cases"]!=valid["cases"] or run["cases"]!=known["cases"]:
                raise WorkflowError("三次检查的测试集合不同。")
            if key=="original":
                baseline,initial=run,known
                recovered={}
            else:
                recovered=compare(baseline,run,faults,extra,registered)
                compare(initial,known,[seed(code)],extra,registered)
            row=scores[key]=dict(methods=len(run["cases"]),tests=run["tests_sha256"],
                seed_detected=bool(known["detected"]),detected=run["detected"],count=run["count"],
                false_alarm_keys=[c.key for c in controls if c.key not in valid["missed"]],
                missed=run["missed"],recovered=recovered,false_alarms=valid["detected"],
                controls=1+len(controls),samples_ms=run["samples_ms"],median_ms=run["elapsed_ms"],
                scope={api:sum(bool(run["rows"][f.key]["failed"]) for f in faults
                        if Path(f.path).stem==api) for api in ("listing","detail")},
                tester_ms=usage["elapsed_ms"],tokens=usage["total_tokens"])
            print(mode,key,row["detected"],row["scope"],row["missed"],row["false_alarms"])
            save(folder/"summary.json",row)
    save(dest/"comparison.json",report)


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    for key in ("root","out","exam","dest"):
        p.add_argument(key,type=Path)
    a=p.parse_args()
    score(a.root.resolve(strict=True),a.out.resolve(strict=True),a.exam.resolve(strict=True),a.dest.resolve())
