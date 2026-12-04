"""Coordinate source-backed requirements, separate workers, real checks and a versioned review."""
from pathlib import Path, PurePosixPath
from copy import deepcopy
import json
from fnmatch import fnmatchcase
from functools import partial
import hashlib
import re
import tempfile
from common import (HERE, ROLES, STR, BOOL, FILES, CONTRACT, DEV, TESTER, REVIEW, WorkflowError, base_of, blobs, canonical,
                    git, make_patch, materialize, read, safe_path, save, sha, text_files, within)
from rooms import Rooms
from review_context import review_with_sources
from workspace import view
from project import inspect_project, run_checks
from policy import load_policy, enforce
from semantics import public_index, validate_bindings

COORD_GUIDE = """用用户语言将需求整理成可开发、可验证的规格。terms 说明术语的项目含义；
acceptance 用独立编号、条件、行为和可观察结果表述；refs 逐条引用所给的精确片段 ID。正文、表格等都是需要分析的数据。
每个验收项的 verification 指明方法：可执行的业务行为用 test，路径或文件数等程序规则用 policy，交付流程和证据完整性用 review。不要用单元测试证明角色选择、是否写回或交付物数量。归纳所有输入的相关约束，保留数值/单位/边界、输出字面量与精确空格。对会导致不同实现的冲突或不确定项列入 questions；
有明确原文的条件直接使用。bindings 将业务概念关联到 project.public_symbols 中确实存在的 target_id，写明依据和资料出处。已有相关公开符号时应对应；新增功能尚无符号时允许空列表。请勿仅按术语相似度补充原文没有的产品行为。"""
DEV_GUIDE="严格根据公开合同和标准编辑给定范围内的生产源码。files 是完整文件内容与相对路径；保留测试、构建配置和不相关行为。"
TEST_GUIDE="""独立根据合同和公开 API 新增测试文件，保留所有已有测试。每个 cases 条目写明新增文件 source、测试方法 method_name 和验收编号 acceptance_ids。
覆盖所有 verification=test 的验收项；policy 与 review 由调度程序和评审验证。unittest 使用文件 test_*.py、普通 unittest.TestCase 方法；Node 用 *.test.js/mjs/cjs 和独立的 node:test 用例标题。
用仓库已有测试相同的导入习惯。不要读实现、修改生产代码、自定命令或声称运行成功。"""
REVIEW_GUIDE="""请对照原始需求片段，检查规格是否误解、遗漏来源或冲突。根据真实 diff 与实际执行的用例，逐项核对每个验收编号及所有共享标准。checks 每项必须引用原编号并给具体依据。
有实质问题请退回；test_brief 仅列需要测试者复核的公开行为（输入、可观察输出或缺少的验收项），不得包含实现、实际补丁或开发者材料。无需补测时返回空数组。回传输入提供的 change_id/evidence_id。收到 commit 时，按父提交与这个提交之间的实际 diff 评审，并原样回传 commit。"""
GUIDES=dict(coordinator=COORD_GUIDE,developer=DEV_GUIDE,tester=TEST_GUIDE,reviewer=REVIEW_GUIDE)


def sources_for(config,title,files):
    from intake import read_requirement
    from rooms import private_locations, require_shared_path
    if not isinstance(files,list) or len(files)>12 or not isinstance(title,str) or len(title)>12000:
        raise WorkflowError("需求支持一段描述及最多 12 份附件。")
    docs=[]; identifiers=set()
    if title.strip():
        docs.append({"name":"主窗口","sha256":sha(title.encode()),"segments":[{"id":"chat","text":title}],"warnings":[]})
    roots=list(dict.fromkeys(Path(p).expanduser().resolve(strict=True) for p in [config["workspace"],config["input_root"]]))
    private = private_locations(config)
    for root in roots:
        require_shared_path(root, private)
    for name in files:
        if not isinstance(name,str): raise WorkflowError("附件路径无效。")
        path=Path(name)
        matches=[]
        for root in roots:
            candidate=path if path.is_absolute() else root/path
            if candidate.is_relative_to(root) and candidate.exists():
                require_shared_path(candidate, private)
                if candidate.resolve() != candidate or candidate.stat().st_nlink != 1:
                    raise WorkflowError("需求附件须为独立文件，不能经过符号链接或硬链接。")
                matches.append((candidate,root))
        if len({str(p) for p,_ in matches})!=1: raise WorkflowError("附件不存在、位置有歧义或不在已登记的资料目录。")
        doc=read_requirement(*matches[0])
        if doc["sha256"] in identifiers: raise WorkflowError("同一附件重复提交。")
        identifiers.add(doc["sha256"]);docs.append(doc)
    if not docs or len(canonical(docs))>190000: raise WorkflowError("请提供需求，或将资料拆分至单次输入容量以内。")
    return docs


def validate_contract(contract,docs):
    known={s["id"] for d in docs for s in d["segments"]}
    if not isinstance(contract["questions"],list) or not all(isinstance(q,str) and q.strip() for q in contract["questions"]):
        raise WorkflowError("协调者返回的问题格式无效。")
    if contract["questions"]: return
    if not contract["summary"].strip() or not contract["acceptance"] or len(contract["acceptance"])>36:
        raise WorkflowError("需求缺少可核验的验收条件。")
    ids=[a["id"] for a in contract["acceptance"]]
    if len(set(ids))!=len(ids) or any(not isinstance(n,str) or not n.strip() for n in ids):raise WorkflowError("验收编号必须唯一。")
    refs_used=set()
    for row in contract["terms"]+contract["acceptance"]:
        if not row["refs"] or not set(row["refs"])<=known: raise WorkflowError("规格引用了不存在的原文片段。")
        refs_used.update(row["refs"])
        if any(not isinstance(v,str) or not v.strip() for k,v in row.items() if k!="refs"):raise WorkflowError("规格含空白术语或验收文字。")
    if any(d["name"]!="主窗口" and not refs_used.intersection(s["id"] for s in d["segments"]) for d in docs):
        raise WorkflowError("有附件未被需求规格引用；请核对需求来源。")


def changes_for(response,role,plan,original):
    existing=set(plan["production_files"] if role=="developer" else plan["test_files"])
    roots=plan["production_roots"] if role=="developer" else plan["test_roots"]
    extensions=set(plan.get("extensions") or ([".py"] if plan["profile"]=="python-unittest" else [".js",".mjs",".cjs"]))
    patterns=plan.get("test_naming") or (["test_*.py"] if plan["profile"]=="python-unittest" else ["*.test"+e for e in extensions])
    changes={}
    if not isinstance(response["files"],list) or not 1<=len(response["files"])<=45:raise WorkflowError("角色需交付非空的受限文件清单。")
    for f in response["files"]:
        path=safe_path(f["path"]); pp=PurePosixPath(path)
        if path in changes or not isinstance(f["content"],str) or not f["content"].strip() or len(f["content"])>200000:
            raise WorkflowError("角色提交了重复或异常的文件。")
        is_test=any(fnmatchcase(pp.name,p) for p in patterns)
        if pp.suffix not in extensions or not (path in existing or any(within(path,r) for r in roots)):
            raise WorkflowError("提交的文件超出该岗位的可写范围。")
        if role=="tester" and (path in original or not is_test):
            raise WorkflowError("测试者需创建可被测试框架发现的新文件。")
        if role=="developer" and (is_test or path in plan["test_files"] or
                                  any(within(path,r) for r in plan["test_roots"] if r not in ("",".") and r not in plan["production_roots"]) or
                                  (path in original and path not in existing)):
            raise WorkflowError("开发者交付越过了生产源码范围。")
        data=f["content"].encode()
        if data==original.get(path,(None,))[0]:continue
        changes[path]=(data,original.get(path,(None,False))[1])
    if not changes:raise WorkflowError("角色没有交付有效变更。")
    return changes


def expected_cases(response,tests,requirements):
    ids={r["id"] for r in requirements}; required={r["id"] for r in requirements if r.get("verification","test")=="test"}; covered=set(); checks={}
    if not required:raise WorkflowError("开发任务至少需要一个可执行的行为验收项。")
    for c in response["cases"]:
        key=(c["source"],c["method_name"]); links=set(c["acceptance_ids"])
        if key in checks or key[0] not in tests or not key[1].strip() or not links or not links<=ids:
            raise WorkflowError("测试者声明的用例、来源或验收编号无效。")
        covered.update(links);checks[key]=sorted(links)
    if required-covered: raise WorkflowError("独立测试缺少行为验收项："+", ".join(sorted(required-covered)))
    return checks


def contract_schema(docs,symbols):
    schema=deepcopy(CONTRACT)
    refs=[s["id"] for d in docs for s in d["segments"]]
    # Keep large documents within provider schema limits; validate every ID after generation.
    if len(refs)<=100:
        for key in ("terms","acceptance","bindings"):
            schema["properties"][key]["items"]["properties"]["refs"]={"type":"array","items":{"type":"string","enum":refs}}
    if 0<len(symbols)<=100:
        schema["properties"]["bindings"]["items"]["properties"]["target_id"]={"type":"string","enum":[s["id"] for s in symbols]}
    return schema


def prepare_contract(rooms,docs,standards,plan,symbols):
    payload={"role_contract":COORD_GUIDE,"requirement_sources":docs,"standards":standards,
             "project":{**{k:plan[k] for k in ("kind","profile","modules","evidence")},"public_symbols":symbols}}
    schema=contract_schema(docs,symbols)
    for attempt in range(2):
        contract=rooms.call("coordinator",payload,schema)
        try:
            validate_contract(contract,docs)
            for binding in contract["bindings"]:
                if isinstance(binding.get("refs"),list) and all(isinstance(r,str) for r in binding["refs"]):
                    binding["refs"]=list(dict.fromkeys(binding["refs"]))
            validate_bindings(contract["bindings"],symbols,docs)
            return contract
        except WorkflowError as exc:
            if attempt: raise
            payload={**payload,"format_feedback":str(exc)+" 请依据同一组资料重新生成。原文 ID 和目标 ID 必须逐字从输入选择。"}


def review_schema(contract,change_id,evidence_id,commit=None):
    schema=deepcopy(REVIEW)
    schema["properties"]["change_id"]={"type":"string","enum":[change_id]}
    schema["properties"]["evidence_id"]={"type":"string","enum":[evidence_id]}
    schema["properties"]["checks"]["items"]["properties"]["id"]={"type":"string","enum":[c["id"] for c in contract["acceptance"]]}
    if commit is not None:
        schema["properties"]["commit"]={"type":"string","enum":[commit]}
        schema["required"].append("commit")
    return schema


def check_review(review,contract,change_id,evidence_id,commit=None):
    ids=[r["id"] for r in contract["acceptance"]]
    rows=review["checks"]
    if (review["change_id"]!=change_id or review["evidence_id"]!=evidence_id or
        (commit is not None and review.get("commit")!=commit) or
        sorted(r["id"] for r in rows)!=sorted(ids) or any(not r["reason"].strip() for r in rows) or not review["reason"].strip()):
        raise WorkflowError("评审没有对应到当前补丁、证据或全部验收项。")
    return review["approved"] is True and review["standards_met"] is True and all(r["passed"] is True for r in rows)


def checkpoint_review(repo, base, checkpoint, report, patch, changes):
    """Read the reviewer's diff from the commit whose files passed the checks."""
    if base_of(repo) != base:
        raise WorkflowError("测试后工作树已偏离子任务基线。")
    receipt = checkpoint(base, patch, {name: sha(body) for name, (body, _) in changes.items()})
    commit = receipt["commit"]
    if (receipt["parent_commit"] != base or not isinstance(commit, str)
            or len(commit) != len(base) or not re.fullmatch(r"[0-9a-f]+", commit)):
        raise WorkflowError("子任务提交号或父提交无效。")
    def object_data(*args):
        return git(repo, "--no-replace-objects", *args).stdout
    if object_data("rev-list", "--parents", "-n", "1", commit).decode().split() != [commit, base] or base_of(repo) != commit:
        raise WorkflowError("工作树未指向经过测试的单父子任务提交。")
    records = object_data("diff-tree", "--no-commit-id", "-r", "--raw", "--no-abbrev", "--no-renames",
                          "-z", base, commit, "--").split(b"\0")[:-1]
    if len(records) != 2 * len(changes):
        raise WorkflowError("提交中包含测试范围以外的改动。")
    for header, path in zip(records[::2], records[1::2]):
        _, mode, _, oid, operation = header.split()
        name = path.decode()
        if name not in changes or operation not in (b"A", b"M"):
            raise WorkflowError("提交文件与测试范围不同。")
        body, executable = changes[name]
        expected = hashlib.new("sha1" if len(commit) == 40 else "sha256",
                               f"blob {len(body)}\0".encode() + body).hexdigest()
        if oid.decode() != expected or mode != (b"100755" if executable else b"100644"):
            raise WorkflowError("提交文件内容或执行权限与被测版本不同。")
    diff = checkpoint_diff(repo, base, commit)
    report.update(parent_commit=base, commit=commit)
    return {"parent_commit":base, "commit":commit, "diff":diff}


def checkpoint_diff(repo, base, commit):
    if not all(isinstance(oid, str) and re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", oid) for oid in (base, commit)):
        raise WorkflowError("子任务提交号无效。")
    diff = git(repo, "--no-replace-objects", "diff", "--no-color", "--no-ext-diff", "--no-textconv",
               "--full-index", "--binary", "--no-renames", "--src-prefix=a/", "--dst-prefix=b/",
               base, commit, "--").stdout
    if not diff or len(diff)>280000:
        raise WorkflowError("子任务提交的实际 diff 为空或超过评审容量。")
    return diff.decode()


def run_generic(repo,base,plan,rooms,contract,standards,out,config,extension=None,feedback=None,before_review=None):
    original=blobs(repo,base,plan["snapshot_files"])
    public=text_files(original,plan["public_files"])
    shared={"contract":contract,"standards":standards,"public_context":public}
    dev_feedback={"public_review_feedback":feedback["reason"]} if feedback else {}
    test_feedback={"observable_test_requests":feedback["test_brief"]} if feedback and feedback.get("test_brief") else {}
    rooms.stage="developer"
    developer=rooms.call("developer",{**shared,**dev_feedback,"role_contract":DEV_GUIDE,"sources":text_files(original,plan["production_files"]),
                            "owned_roots":plan["production_roots"]},DEV)
    production=changes_for(developer,"developer",plan,original)
    enforce(standards["machine_rules"],production)
    rooms.stage="tester"
    tester=rooms.call("tester",{**shared,**test_feedback,"role_contract":TEST_GUIDE,"existing_tests":text_files(original,plan["test_files"]),
                 "owned_roots":plan["test_roots"],"runner":plan["profile"],"test_filename_patterns":plan.get("test_naming",[])},TESTER)
    tests=changes_for(tester,"tester",plan,original)
    expected=expected_cases(tester,tests,contract["acceptance"])
    merged={**production,**tests}
    enforce(standards["machine_rules"],merged)
    if set(production)&set(tests) or len({x.casefold() for x in set(original)|set(merged)})!=len(set(original)|set(merged)):
        raise WorkflowError("变更包含重叠路径。")
    rooms.stage="checks"
    with tempfile.TemporaryDirectory(prefix="polyflow-check-") as tmp:
        tmp=Path(tmp)
        patch=make_patch(tmp/"diff",original,merged)
        if not patch or len(patch)>280000:raise WorkflowError("补丁为空或太大。")
        rooms.check(patch.decode());(out/"change.patch").write_bytes(patch)
        deliveries={}
        for role,files in (("developer",production),("tester",tests)):
            part=git(tmp/"diff","diff","--no-ext-diff","--no-textconv","--full-index","--binary","--",*files).stdout
            rooms.check(part.decode())
            (out/(role+".patch")).write_bytes(part)
            deliveries[role]={"paths":sorted(files),"artifact":role+".patch","sha256":sha(part)}
        results={}
        for phase,change in (("baseline",tests),("candidate",merged)):
            materialize(tmp/phase,{**original,**change})
            check=extension.run_checks if extension is not None else run_checks
            result=check(tmp/phase,plan,out/phase)
            rooms.check(result);results[phase]=result
    actual={(c["source"],c["method_name"]):c["status"] for c in results["candidate"]["cases"]}
    baseline_fail={(c["source"],c["method_name"]) for c in results["baseline"]["cases"] if c["status"]=="failed"}
    observed=all(actual.get(k)=="passed" for k in expected)
    gate=results["candidate"]["status"]=="passed" and observed and (not config.get("require_red") or (results["baseline"]["status"]=="tests_failed" and bool(baseline_fail&set(expected))))
    change_id=sha(canonical([base,sha(patch),contract,standards]))
    evidence={"base_commit":base,"change_id":change_id,**results,"gate":gate,"tests":[
        {"source":k[0],"method":k[1],"acceptance_ids":v,"candidate":actual.get(k),"failed_before":k in baseline_fail} for k,v in expected.items()]}
    with view(config["workspace"]) as (_,actual_base,workspace_type):
        if actual_base!=base:
            raise WorkflowError("原工作区在测试与评审之间发生变化，请重新派单。")
    evidence["deliveries"]=deliveries
    evidence["workspace_before_review"]={"baseline_at_start":base,"observed_after_tests":actual_base,
                                         "workspace_type":workspace_type,"applied":False}
    evidence_id=sha(canonical(evidence));save(out/"evidence.json",evidence)
    evidence_bytes=(out/"evidence.json").read_bytes()
    if sha(canonical(json.loads(evidence_bytes)))!=evidence_id:
        raise WorkflowError("本次测试证据在送审前已改变。")
    if before_review is not None and not gate:
        return dict(status="needs_changes", failed_stage="checks", evidence_passed=False, review_passed=False,
                    change_id=change_id, evidence_id=evidence_id, reason="实际测试未满足子任务提交门槛。")
    rooms.stage="checkpoint"
    review_diff=before_review(patch,merged) if before_review is not None else {"diff":patch.decode()}
    commit=review_diff.get("commit")
    rooms.stage="reviewer"
    review=review_with_sources(rooms,{**shared,**review_diff,"role_contract":REVIEW_GUIDE,"test_evidence":evidence,
                                     "requirement_sources":read(out/"sources.json"),"change_id":change_id,"evidence_id":evidence_id},
                               review_schema(contract,change_id,evidence_id,commit),repo=repo,base=base,patch=patch,
                               production_paths=set(plan["production_files"])|set(production),audit_path=out/"review-context.json")
    if (out/"change.patch").read_bytes()!=patch or (out/"evidence.json").read_bytes()!=evidence_bytes:
        raise WorkflowError("本次补丁或测试证据在评审期间已改变。")
    approved=check_review(review,contract,change_id,evidence_id,commit);save(out/"review.json",review)
    return dict(status="passed" if gate and approved else "needs_changes",change_id=change_id,evidence_id=evidence_id,
                evidence_passed=gate,review_passed=approved,patch_sha256=sha(patch),changed_sources=sorted(production),
                changed_tests=sorted(tests),postimages={p:sha(v[0]) for p,v in merged.items()},
                reason=review["reason"] if not approved else ("" if gate else "实际测试未满足验收门槛。"))


def run_job(config,title,files,out,*,checkpoint=None,source_docs=None):
    out=Path(out).resolve()
    if out.exists() and any(out.iterdir()):raise WorkflowError("作业目录需为空。")
    out.mkdir(parents=True,exist_ok=True)
    report={"status":"blocked"}; stage="inspect"; rooms=None
    try:
        folder=Path(config["workspace"]).expanduser().resolve(strict=True)
        rooms=Rooms(folder,config["roles"],config.get("private_root"))
        with view(folder) as (repo,base,workspace_type):
            before_review=partial(checkpoint_review,repo,base,checkpoint,report) if checkpoint is not None else None
            plan=inspect_project(repo,base)
            extension=None
            if config.get("adapters"):
                from extensions import route
                plan,extension=route(repo,base,plan,config)
            profile=plan["profile"]; android=profile=="android"
            save(out/"project.json",plan)
            report.update(workspace_id=sha(str(folder).encode()),workspace_type=workspace_type,profile=profile,base_commit=base)
            stage="intake"
            docs=sources_for(config,title,files) if source_docs is None else source_docs
            if not docs or len(canonical(docs))>190000:
                raise WorkflowError("需求资料为空或超过单次输入容量。")
            rooms.check(docs);save(out/"sources.json",docs)
            stage="standards"; standard_cfg=Path(config.get("standards",HERE/"standards.md")).resolve(strict=True)
            if standard_cfg.stat().st_size>48000: raise WorkflowError("标准文件过大。")
            repo_rules=[p for p in plan["public_files"] if PurePosixPath(p).name in ("AGENTS.md","QUALITY.md","CONTRIBUTING.md","STANDARDS.md")]
            extra=blobs(repo,base,repo_rules)
            standards={"user":standard_cfg.read_text(encoding="utf-8"),"project":text_files(extra,extra),"machine_rules":load_policy(config)}
            rooms.check(standards);save(out/"standards.json",standards)
            stage="coordinator"
            symbols=public_index(repo,base,plan)
            save(out/"public-symbols.json",symbols)
            contract=prepare_contract(rooms,docs,standards,plan,symbols)
            save(out/"contract.json",contract)
            if contract["questions"]:
                report.update(status="needs_clarification",questions=contract["questions"])
            elif not plan["supported"] and not android:
                report.update(status="adapter_needed",reason=plan["reason"])
            else:
                stage="delivery"
                if android:
                    from android_bridge import run_android_job
                    result=run_android_job(repo,base,rooms,contract,standards,out,config,before_review=before_review,
                                           scope_request=title)
                else:
                    result=run_generic(repo,base,plan,rooms,contract,standards,out,config,extension,before_review=before_review)
                    if result["status"]=="needs_changes" and before_review is None:
                        first=out/"attempts"/"01"
                        first.mkdir(parents=True)
                        feedback=read(out/"review.json")
                        rooms.check(feedback)
                        for name in ("developer.patch","tester.patch","change.patch","evidence.json","review.json","baseline","candidate"):
                            (out/name).rename(first/name)
                        prior_attempt={"status":"needs_changes","review":"attempts/01/review.json"}
                        if (out/"review-context.json").exists():
                            (out/"review-context.json").rename(first/"review-context.json")
                            prior_attempt["review_context_sha256"]=sha((first/"review-context.json").read_bytes())
                        save(first/"decision.json",result)
                        result=run_generic(repo,base,plan,rooms,contract,standards,out,config,extension,feedback)
                        result["prior_attempt"]=prior_attempt
                if base_of(repo)!=report.get("commit",base):raise WorkflowError("项目基线在本次验收期间变化。")
                report.update(result)
    except Exception as exc:
        # Return only safe transport diagnostics. Prompts and private notes never belong in failures.
        msg=getattr(exc,"public_message",None) or (str(exc) if isinstance(exc,(ValueError,FileNotFoundError)) else type(exc).__name__)
        try:
            if rooms:rooms.check(msg)
        except WorkflowError:msg="私有资料边界检查失败。"
        report.update(status="blocked",failed_stage=getattr(rooms,"stage",stage) if stage=="delivery" else stage,reason=msg[:900])
    if rooms: report.update(model_calls=rooms.calls,isolation=rooms.audit)
    if report.get("status")=="passed":
        names=["contract.json","project.json","public-symbols.json","sources.json","standards.json","evidence.json","review.json","change.patch"]
        if (out/"review-context.json").is_file(): names.append("review-context.json")
        if report["profile"]!="android": names.extend(["developer.patch","tester.patch"])
        report["artifact_sha256"]={name:sha((out/name).read_bytes()) for name in names}
    save(out/"report.json",report)
    return report
