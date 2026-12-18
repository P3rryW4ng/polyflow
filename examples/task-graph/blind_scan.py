"""Check proposals with independent example probes before scoring original tests."""
import argparse
import ast
import json
from pathlib import Path
from time import monotonic_ns

from blind_generate import digest, load_pair, read, save, sha, snapshot_digest, WorkflowError
from mutation_testing import Mutation, measure
from mutations import MODES, repeat

ORACLE = Path(__file__).with_name("blind_oracle.py")
REF = {"label":"A1", "listing":"B1", "detail":"C1"}


def validate(path, body, original):
    """Only the simple expressions and APIs of this fixture may reach the sandbox."""
    if path not in original or Path(path).stem not in REF or len(body)>4000:
        raise WorkflowError("unexpected path or size")
    tree = ast.parse(body)
    base = ast.parse(original[path])
    if (not isinstance(tree.body[-1], ast.FunctionDef)
            or [ast.dump(n) for n in tree.body[:-1]] != [ast.dump(n) for n in base.body[:-1]]):
        raise WorkflowError("module boundary")
    fn = tree.body[-1]
    if (fn.name != "render" or fn.decorator_list or fn.returns
            or ast.dump(fn.args) != ast.dump(base.body[-1].args)):
        raise WorkflowError("API changed")
    allowed = (ast.FunctionDef, ast.arguments, ast.arg, ast.If, ast.Assign, ast.Return, ast.Expr,
               ast.IfExp, ast.Compare, ast.cmpop, ast.BoolOp, ast.boolop, ast.UnaryOp,
               ast.Not, ast.USub, ast.BinOp, ast.Add, ast.Sub, ast.Name, ast.Load, ast.Store,
               ast.Constant, ast.JoinedStr, ast.FormattedValue, ast.Call, ast.Attribute)
    for n in ast.walk(fn):
        if (not isinstance(n, allowed) or (isinstance(n,ast.FunctionDef) and n is not fn)
                or (isinstance(n,ast.Name) and n.id.startswith("_"))
                or (isinstance(n,ast.Call) and not isinstance(n.func,ast.Attribute))
                or (isinstance(n,ast.Attribute) and ast.unparse(n) != "label.render")):
            raise WorkflowError("outside the example's expression subset")
    return ast.dump(tree)


def read_frozen(out, mode):
    response = read(out/mode/"proposals.json")
    meta = read(out/mode/"receipt.json")
    if digest(response) != meta["frozen"] or meta["public"] != digest(read(out/"public.json")):
        raise WorkflowError("冻结的生成输入或输出不一致。")
    return response["samples"]


def fingerprint(row, folder):
    failures = sorted(c["method_name"].removeprefix("test_") for c in row["failed"])
    trace, = [json.loads(line[9:]) for line in (folder/"check.log").read_text().splitlines()
              if line.startswith("OBSERVED=")]
    return dict(failures=failures, trace=trace)


def qualify(code, candidates, folder):
    oracle = {"tests/test_probe.py":(ORACLE.read_bytes(),False)}
    seen, audit, faults = set(), {}, []
    original = {p:b.decode() for p,(b,_) in code.items()}
    for key, proposal in candidates.items():
        path, content = proposal["path"], proposal["content"]
        item = audit[key] = dict(path=path, operator=proposal["operator"])
        try:
            identity = (path, validate(path,content,original))
            if identity in seen or identity[1] == ast.dump(ast.parse(original[path])):
                item.update(status="duplicate")
                continue
            seen.add(identity)
            fault = Mutation(key,path,content.encode(),REF[Path(path).stem],proposal["reason"])
        except (ValueError, SyntaxError, IndexError) as exc:
            item.update(status="invalid", error=str(exc))
            continue
        captures = []
        for trial in ("1","2"):
            place = folder/key/trial
            try:
                run = measure(code,oracle,[fault],place)
            except WorkflowError:
                # Stop on infrastructure failure. Broken Python samples never count as catches.
                report = place/key/"checks.json"
                if not report.is_file() or not read(report).get("errors"):
                    raise
                item.update(status="runtime_error")
                break
            captures.append(fingerprint(run["rows"][key], place/key))
        if len(captures) != 2:
            continue
        if captures[0] != captures[1]:
            item.update(status="unstable")
        elif not captures[0]["failures"]:
            item.update(status="unverified")
        else:
            item.update(status="valid", **captures[0])
            faults.append(fault)
    return faults, audit


def generated(out):
    return {f"{prefix}{i}":v for mode,prefix in [("syntax","b"),("risk","r")]
            for i,v in enumerate(read_frozen(out,mode),1)}


def scan(root, out):
    groups, _, _ = load_pair(root)
    code = groups["serial"]["code"]
    spec = read(out/"settings.json")
    if (spec["source"] != snapshot_digest(code) or spec["tests"] !=
            {k:snapshot_digest(g["tests"]) for k,g in groups.items()}):
        raise WorkflowError("源码或原有用例已变化。")
    folder = out/"scan"
    folder.mkdir()
    proposals = generated(out)
    data = dict(proposals=digest(proposals),oracle=sha(ORACLE.read_bytes()),groups={})
    for arm, prefixes in (("B","b"),("C","br")):
        started = monotonic_ns()
        faults, audit = qualify(code,{k:v for k,v in proposals.items() if k[0] in prefixes},folder/arm/"pre")
        entry = dict(audit=audit,precheck_ms=(monotonic_ns()-started)/1e6,scores={})
        for mode in MODES:
            if faults:
                row = repeat(code,groups[mode]["tests"],faults,folder/arm/mode)
                entry["scores"][mode] = row
                print(arm, mode, row["count"], row["detected"], row["missed"], row["elapsed_ms"])
        data["groups"][arm] = entry
        save(folder/arm/"receipt.json",entry)
    for key, item in data["groups"]["B"]["audit"].items():
        if data["groups"]["C"]["audit"][key] != item:
            raise WorkflowError("两组共用的程序样本实测不一致。")
        if item["status"] == "valid":
            for mode in MODES:
                first, second = (data["groups"][arm]["scores"][mode]["rows"][key] for arm in ("B","C"))
                if first["failed"] != second["failed"] or first["source_sha256"] != second["source_sha256"]:
                    raise WorkflowError("共用样本在原测试下表现不一致。")
    save(folder/"primary.json",data)


if __name__ == "__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("root",type=Path)
    p.add_argument("out",type=Path)
    args=p.parse_args()
    scan(args.root.resolve(strict=True),args.out.resolve(strict=True))
