"""Coordinate source-backed requirements, separate workers, real checks and a versioned review."""
import ast
from pathlib import Path, PurePosixPath
from copy import deepcopy
import json
from fnmatch import fnmatchcase
from functools import partial
import hashlib
import re
import tempfile
from common import (HERE, ROLES, STR, BOOL, FILES, CONTRACT, DEV, TESTER, REVIEW, MAINTENANCE_COST, WorkflowError, base_of, blobs, canonical,
                    git, make_patch, materialize, read, safe_path, save, sha, snapshot_digest, text_files, within)
from orchestration import Execution, NotReproduced
from role_notes import private_roots, rooms_for_job
from review_context import review_with_sources
from workspace import view
from project import inspect_project, run_checks
from typescript_vitest import PROFILE as VITEST, prepare as prepare_vitest
from policy import load_policy, enforce
from semantics import public_index
from coordinator_strategy import COORD_GUIDE, MARKDOWN_SECTIONS, configured_strategy, contract_schema, prepare_contract, validate_contract

SCOPE_GUIDE="""合同 acceptance 中每条 evidence 的需求原文界定本单交付的行为。verification_hint、摘要、符号与公开文档用于理解原文。项目标准约束已涉及的实现和质量；其中举例的页面、API 或边界本身不构成本单新增行为。"""
DEV_GUIDE=SCOPE_GUIDE+"实现引文要求的最小变更，保留已有行为和消费者。files 是完整文件内容与相对路径；保留测试、构建配置和不相关行为。"
TEST_GUIDE=SCOPE_GUIDE+"""独立根据合同原文和公开 API 新增测试文件，保留所有已有测试。新用例的期望须由所链条款的引文支持，或验证本次变更涉及的已有行为；无需为未交付的功能另立用例。每个 cases 条目写明新增文件 source、测试方法 method_name 和验收编号 acceptance_ids。
覆盖所有 verification=test 的验收项；policy 与 review 由调度程序和评审验证。unittest 使用文件 test_*.py、普通 unittest.TestCase 方法；Node 用 *.test.js/mjs/cjs 和独立的 node:test 用例标题。
用仓库已有测试相同的导入习惯。不要读实现、修改生产代码、自定命令或声称运行成功。"""
REVIEW_GUIDE=SCOPE_GUIDE+"""请逐项核对引用的需求原文、实际改动和测试断言。若发现无原文支持的新行为或断言，指出差异并要求移除；不能要求为这项额外功能补测或补实现。适用的项目质量约束及已受影响的既有行为仍需核对。根据真实 diff 与实际执行的用例，逐项核对每个验收编号及所有共享标准。checks 每项必须引用原编号并给具体依据。
有实质问题请退回；test_brief 仅列需要测试者复核的公开行为（输入、可观察输出或缺少的验收项），不得包含实现、实际补丁或开发者材料。无需补测时返回空数组。回传输入提供的 change_id/evidence_id。收到 commit 时，按父提交与这个提交之间的实际 diff 评审，并原样回传 commit。
maintenance_cost 单独记录维护成本，业务裁决仍填 approved。先核对开发说明写了什么，再根据实际差异和调用关系检查它是否完整。即使说明写清了某种做法的好处，也要核对是否漏掉了新增或修改调用方时多出的选择、依赖或维护工作。status 填已说明、有遗漏或不适用，explanation 指出具体说明、遗漏或不适用的原因。code_evidence 引用实际文件、符号和调用路径，核实说明是否成立。observed 只列已执行测试中观察到的行为，注明对应场景。inferred 列根据代码推断的后果，交代条件和因果，不能当作实测。没有对应依据时数组留空。"""
GUIDES=dict(coordinator=COORD_GUIDE,developer=DEV_GUIDE,tester=TEST_GUIDE,reviewer=REVIEW_GUIDE)


def sources_for(config,title,files):
    from intake import read_requirement
    from rooms import require_shared_path
    if not isinstance(files,list) or len(files)>12 or not isinstance(title,str) or len(title)>12000:
        raise WorkflowError("需求支持一段描述及最多 12 份附件。")
    docs=[]; identifiers=set()
    markdown_sections = configured_strategy(config) == MARKDOWN_SECTIONS
    if title.strip():
        docs.append({"name":"主窗口","sha256":sha(title.encode()),"segments":[{"id":"chat","text":title}],"warnings":[]})
    roots=list(dict.fromkeys(Path(p).expanduser().resolve(strict=True) for p in [config["workspace"],config["input_root"]]))
    private = private_roots(config)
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
        doc=read_requirement(*matches[0], markdown_sections=markdown_sections)
        if doc["sha256"] in identifiers: raise WorkflowError("同一附件重复提交。")
        identifiers.add(doc["sha256"]);docs.append(doc)
    if not docs or len(canonical(docs))>190000: raise WorkflowError("请提供需求，或将资料拆分至单次输入容量以内。")
    return docs


def _extends_python_tests(before, after):
    """Keep existing Python test definitions and their surrounding statements."""
    def contains(old, new):
        remaining = iter(new)
        for statement in old:
            for candidate in remaining:
                if ast.dump(statement) == ast.dump(candidate):
                    break
                if isinstance(statement, ast.ClassDef) and isinstance(candidate, ast.ClassDef):
                    lhs, rhs = deepcopy(statement), deepcopy(candidate)
                    lhs.body = rhs.body = []
                    if ast.dump(lhs) == ast.dump(rhs) and contains(statement.body, candidate.body):
                        break
            else:
                return False
        names = [node.name for node in new if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))]
        return len(names) == len(set(names))

    try:
        return contains(ast.parse(before).body, ast.parse(after).body)
    except (SyntaxError, ValueError):
        return False


def changes_for(response,role,plan,original,*,extend_tests=False):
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
        if role=="tester":
            if not is_test or (path in original and not (extend_tests and path in existing
                                                         and _extends_python_tests(original[path][0], f["content"]))):
                raise WorkflowError("测试者须交付可发现的新用例，并保留既有测试定义和语句。")
        if role=="developer" and (is_test or path in plan["test_files"] or
                                  any(within(path,r) for r in plan["test_roots"] if r not in ("",".") and r not in plan["production_roots"]) or
                                  (path in original and path not in existing)):
            raise WorkflowError("开发者交付越过了生产源码范围。")
        data=f["content"].encode()
        if data==original.get(path,(None,))[0]:continue
        changes[path]=(data,original.get(path,(None,False))[1])
    if not changes:raise WorkflowError("角色没有交付有效变更。")
    return changes


def expected_cases(response,tests,requirements,*,retained=None):
    required={r["id"] for r in requirements if r.get("verification","test")=="test"}; covered=set(); checks={}
    if not required:raise WorkflowError("开发任务至少需要一个可执行的行为验收项。")
    for c in response["cases"]:
        key=(c["source"],c["method_name"]); links=set(c["acceptance_ids"])
        if key in checks or key[0] not in tests or not key[1].strip() or not links or not links<=required:
            raise WorkflowError("测试者声明的用例、来源或验收编号无效。")
        covered.update(links);checks[key]=sorted(links)
    if retained:
        covered.update(link for ids in retained.values() for link in ids)
    if required-covered: raise WorkflowError("独立测试缺少行为验收项："+", ".join(sorted(required-covered)))
    if not checks:
        raise WorkflowError("独立测试须声明实际新增的用例。")
    return checks


def executed_case_statuses(cases, profile):
    if profile != "python-unittest":
        return {(case["source"],case["method_name"]):case["status"] for case in cases}
    by_name = {}
    for case in cases:
        source, method = case["source"], case["method_name"]
        owner = case.get("class_name")
        names = {method}
        if owner:
            names.update((f"{owner}.{method}",f"{owner.rsplit('.', 1)[-1]}.{method}"))
        for name in names:
            by_name.setdefault((source,name), []).append(case["status"])
    return {key:statuses[0] for key,statuses in by_name.items() if len(statuses) == 1}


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
    if "maintenance_cost" in review:
        from providers import check_shape
        cost = review["maintenance_cost"]
        if not check_shape(MAINTENANCE_COST, cost) or not cost["explanation"].strip():
            raise WorkflowError("评审的维护成本记录格式无效。")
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


def delivery_patch(rooms, standards, original, production, tests, out):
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
    return patch, deliveries


def check_generic(repo,base,plan,rooms,contract,standards,out,config,extension=None,feedback=None,*,tester_guidance="",extend_tests=False,
                  vitest=None, existing=None, execution=None):
    execution = execution or Execution("feature")
    original=blobs(repo,base,plan["snapshot_files"])
    public=text_files(original,plan["public_files"])
    shared={"contract":contract,"standards":standards,"public_context":public}
    dev_feedback={"public_review_feedback":feedback["reason"]} if feedback else {}
    test_feedback={"observable_test_requests":feedback["test_brief"]} if feedback and feedback.get("test_brief") else {}
    developer_schema = DEV
    developer_guide = DEV_GUIDE
    if vitest:
        from typescript_trace import baseline as trace_baseline
        call_trace = trace_baseline(vitest, original)
        shared["project_architecture"] = dict(plan["architecture"], baseline_call_trace=call_trace)
        developer_schema = deepcopy(DEV)
        developer_schema["properties"]["reason"] = STR
        developer_schema["required"].append("reason")
        developer_guide += "在 reason 简述规则的维护位置、调用方关系、依据的源码位置以及保留的行为。"
        tester_guidance += (" 使用项目现有的 Vitest 导入和配置能发现的文件名。每个可独立观察的入口各写一个断言。"
                            "method_name 必须是 test 或 it 的原始标题，同文件内标题唯一。")
    def develop():
        execution.steps.append("developer")
        rooms.stage="developer"
        developer=rooms.call("developer",{**shared,**dev_feedback,"role_contract":developer_guide,
                                "sources":text_files(original,plan["production_files"]),
                                "owned_roots":plan["production_roots"]},developer_schema)
        production=changes_for(developer,"developer",plan,original)
        enforce(standards["machine_rules"],production)
        return developer, production

    def design_tests():
        if execution.regression and not test_feedback:
            execution.steps.append("reuse_regression")
            return execution.regression["suite"]
        execution.steps.append("tester")
        if execution.regression:
            test_feedback["retained_tests"] = sorted(execution.regression["suite"][0])
            test_feedback["additional_tests_only"] = True
        rooms.stage="tester"
        tester=rooms.call("tester",{**shared,**test_feedback,"role_contract":TEST_GUIDE+tester_guidance,"existing_tests":text_files(original,plan["test_files"]),
                     "owned_roots":plan["test_roots"],"runner":plan["profile"],"test_filename_patterns":plan.get("test_naming",[])},TESTER)
        tests=changes_for(tester,"tester",plan,original,extend_tests=extend_tests)
        retained = execution.regression.get("suite")
        expected=expected_cases(tester,tests,contract["acceptance"],retained=retained[1] if retained else None)
        enforce(standards["machine_rules"],tests)
        if execution.regression:
            previous, previous_expected = execution.regression["suite"]
            if set(tests).intersection(previous):
                raise WorkflowError("补测必须保留已用于复现的用例，并在独立文件中新增。")
            tests = {**previous, **tests}
            expected = {**previous_expected, **expected}
        if execution.reproduce_first:
            execution.regression["suite"] = (tests, expected)
        return tests, expected

    def check_snapshot(phase, changes):
        if phase == "baseline" and getattr(rooms, "meter", None):
            rooms.meter.testing()
        rooms.stage = "checks"
        execution.steps.append(phase)
        snapshot = {**original, **changes}
        with tempfile.TemporaryDirectory(prefix="polyflow-" + phase + "-") as tmp:
            work = Path(tmp).resolve() / phase
            materialize(work, snapshot)
            if vitest:
                result = vitest.run(work, out/phase)
                result["snapshot_sha256"] = snapshot_digest(snapshot)
                if any((work/path).read_bytes() != body for path, (body, _) in snapshot.items()):
                    raise WorkflowError("Vitest 测试期间源码快照发生变化。")
                save(out/phase/"checks.json",result)
            else:
                check = extension.run_checks if extension is not None else run_checks
                result = check(work, plan, out/phase)
        rooms.check(result)
        return result

    def baseline(suite):
        result = check_snapshot("baseline",suite[0])
        save(out/"baseline"/"checks.json", result)
        with view(config["workspace"]) as (_, actual_base, _):
            if actual_base != base:
                raise WorkflowError("复现期间业务基线发生变化，请重新派单。")
        return result, executed_case_statuses(result.get("cases",[]),plan["profile"])

    (developer, production), (tests, expected), reproduced = execution.prepare(develop, design_tests, baseline)
    merged={**production,**tests}
    patch,deliveries=delivery_patch(rooms,standards,original,production,tests,out)
    results = {"baseline": reproduced if reproduced is not None else check_snapshot("baseline", tests),
               "candidate": check_snapshot("candidate", merged)}
    if vitest:
        errors = [phase for phase, result in results.items() if result["status"] == "error"]
        if errors:
            raise WorkflowError("Vitest 没有产出有效的运行证据，请查看：" +
                                "、".join(phase + "/check.log" for phase in errors))
    actual=executed_case_statuses(results["candidate"]["cases"],plan["profile"])
    baseline=executed_case_statuses(results["baseline"]["cases"],plan["profile"])
    baseline_fail={key for key,status in baseline.items() if status=="failed"}
    observed=all(actual.get(k)=="passed" for k in expected)
    gate=results["candidate"]["status"]=="passed" and observed and (not (execution.reproduce_first or vitest or config.get("require_red")) or (results["baseline"]["status"]=="tests_failed" and bool(baseline_fail&set(expected))))
    change_id=sha(canonical([base,sha(patch),contract,standards]))
    evidence={"base_commit":base,"change_id":change_id,"patch_sha256":sha(patch),**results,"gate":gate,"tests":[
        {"source":k[0],"method":k[1],"acceptance_ids":v,"candidate":actual.get(k),"failed_before":k in baseline_fail} for k,v in expected.items()]}
    if vitest:
        if not developer["reason"].strip():
            raise WorkflowError("开发者须说明源码职责或调用依据。")
        evidence.update(original=existing, call_trace=call_trace,
                        snapshot_paths=sorted(set(original)|set(merged)),
                        implementation=developer["reason"])
    with view(config["workspace"]) as (_,actual_base,workspace_type):
        if actual_base!=base:
            raise WorkflowError("原工作区在测试与评审之间发生变化，请重新派单。")
    if execution.reproduce_first:
        evidence["reproduction"] = {"tests_sha256":snapshot_digest(tests),
                                    "steps":list(execution.steps)}
    evidence["deliveries"]=deliveries
    evidence["workspace_before_review"]={"baseline_at_start":base,"observed_after_tests":actual_base,
                                         "workspace_type":workspace_type,"applied":False}
    return shared,patch,production,tests,evidence


def run_generic(repo,base,plan,rooms,contract,standards,out,config,extension=None,feedback=None,before_review=None,*,execution=None):
    execution = execution or Execution("feature")
    if plan["profile"] == VITEST and extension is None:
        with tempfile.TemporaryDirectory(prefix="polyflow-vitest-") as tmp:
            tmp = Path(tmp).resolve()
            original = blobs(repo,base,plan["snapshot_files"])
            vitest = prepare_vitest(tmp/"dependencies", original, plan)
            materialize(tmp/"original", original)
            existing = vitest.run(tmp/"original", out/"original")
            existing["snapshot_sha256"] = snapshot_digest(original)
            save(out/"original"/"checks.json", existing)
            if existing["status"] != "passed":
                raise WorkflowError("原版 Vitest 用例未通过：" + existing.get("reason", "查看 original/check.log。"))
            shared,patch,production,tests,evidence=check_generic(
                repo,base,plan,rooms,contract,standards,out,config,extension,feedback,vitest=vitest,existing=existing,execution=execution)
    else:
        shared,patch,production,tests,evidence=check_generic(repo,base,plan,rooms,contract,standards,out,config,extension,feedback,execution=execution)
    return review_generic(repo,base,plan,rooms,contract,out,shared,patch,production,tests,evidence,
                          execution.steps,before_review,require_checks=execution.reproduce_first)


def review_generic(repo,base,plan,rooms,contract,out,shared,patch,production,tests,evidence,
                   steps,before_review=None,*,require_checks=True):
    merged={**production,**tests}
    change_id,gate=evidence["change_id"],evidence["gate"]
    if getattr(rooms, "meter", None):
        rooms.meter.testing(evidence)
    evidence_id=sha(canonical(evidence));save(out/"evidence.json",evidence)
    evidence_bytes=(out/"evidence.json").read_bytes()
    if sha(canonical(json.loads(evidence_bytes)))!=evidence_id:
        raise WorkflowError("本次测试证据在送审前已改变。")
    if (before_review is not None or require_checks) and not gate:
        return dict(status="needs_changes", failed_stage="checks", evidence_passed=False, review_passed=False,
                    change_id=change_id, evidence_id=evidence_id, reason="实际测试未满足交付门槛。")
    rooms.stage="checkpoint"
    review_diff=before_review(patch,merged) if before_review is not None else {"diff":patch.decode()}
    commit=review_diff.get("commit")
    rooms.stage="reviewer"
    steps.append("reviewer")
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


def load_clarification(out, checkpoint):
    """Read only the material pinned when the ordinary coordinator paused."""
    from archive_job import _data
    data = {}
    for name, digest in checkpoint["files"].items():
        raw = _data(out/name)
        if sha(raw) != digest:
            raise WorkflowError("等待澄清期间已固定的需求或合同被修改。")
        data[name] = json.loads(raw)
    return data


def run_ordinary_job(job, request, running, *, meter=None):
    out = job/"artifacts"
    options = {}
    if running.get("_coordinator_preflight"):
        from coordinator_resume import verified_inputs
        options = verified_inputs(job, request, running)
        running.pop("_coordinator_preflight")
    if "_answer" in running:
        checkpoint = running["_clarification_checkpoint"]
        previous = load_clarification(out, checkpoint)
        answer = running["_answer"]
        history = previous.get("clarifications.json", [])
        history.append({"answer":answer,"contract_before_answer":previous["contract.json"]})
        text = answer["answer"]
        docs = [*previous["sources.json"],
                {"name":f"用户答复 {len(history)}","sha256":sha(text.encode()),"warnings":[],
                 "segments":[{"id":answer["source_ref"],"text":text}]}]
        options = {"source_docs":docs,"clarification_history":history,"expected_base":checkpoint["base_commit"]}
    if request.get("automatic") is True:
        options["automatic"] = True
    report = run_job(request["config"],request["title"],request["files"],out,meter=meter,workflow=request.get("workflow","feature"),**options)
    if report["status"] == "needs_clarification":
        decisions = report.get("clarifications", [])
        report["question_id"] = sha(canonical([job.name,len(decisions),report["questions"]]))
        names = ["sources.json","contract.json"]
        if decisions:
            names.append("clarifications.json")
        report["clarification_checkpoint"] = {"base_commit":report["base_commit"],
                                              "files":{name:sha((out/name).read_bytes()) for name in names}}
        save(out/"report.json",report)
    return report


def run_job(config,title,files,out,*,checkpoint=None,source_docs=None,meter=None,
            clarification_history=None,expected_base=None,workflow="feature",automatic=False,retry_input=None):
    preview = workflow == "impact-preview"
    execution = None if preview else Execution(workflow)
    out=Path(out).resolve()
    if out.exists() and any(out.iterdir()):
        paused = {"sources.json","contract.json","public-symbols.json","project.json",
                  "standards.json","report.json","clarifications.json"}
        if (not clarification_history and retry_input is None) or any(p.name not in paused or p.is_symlink() or not p.is_file() for p in out.iterdir()):
            raise WorkflowError("作业目录需为空，或仅包含等待澄清的材料。")
    out.mkdir(parents=True,exist_ok=True)
    report={"status":"blocked","workflow":workflow,"workflow_steps":[] if preview else execution.steps}; stage="inspect"; rooms=None
    try:
        folder=Path(config["workspace"]).expanduser().resolve(strict=True)
        rooms=rooms_for_job(folder,config,meter=meter)
        with view(folder) as (repo,base,workspace_type):
            if expected_base is not None and base != expected_base:
                raise WorkflowError("等待澄清期间业务基线已改变。")
            before_review=partial(checkpoint_review,repo,base,checkpoint,report) if checkpoint is not None else None
            plan=inspect_project(repo,base)
            if automatic and not preview and plan["profile"] in ("typescript", VITEST):
                raise WorkflowError("当前 TypeScript 基线需要先预览影响，不能按普通自动单继续开发。请核对项目后重新派单。")
            extension=None
            if not preview and config.get("adapters"):
                from extensions import route
                plan,extension=route(repo,base,plan,config)
            profile=plan["profile"]; android=profile=="android"
            save(out/"project.json",plan)
            report.update(workspace_id=sha(str(folder).encode()),workspace_type=workspace_type,profile=profile,base_commit=base)
            if preview and (not plan["supported"] or profile != VITEST):
                raise WorkflowError("当前只支持单包 TypeScript + Vitest 的影响预览。请核对测试入口与锁文件。")
            stage="intake"
            docs=sources_for(config,title,files) if source_docs is None else source_docs
            if not docs or len(canonical(docs))>190000:
                raise WorkflowError("需求资料为空或超过单次输入容量。")
            rooms.check(docs);save(out/"sources.json",docs)
            if clarification_history:
                decisions = [row["answer"] for row in clarification_history]
                rooms.check(clarification_history)
                save(out/"clarifications.json",clarification_history)
                report["clarifications"] = decisions
            stage="standards"; standard_cfg=Path(config.get("standards",HERE/"standards.md")).resolve(strict=True)
            if standard_cfg.stat().st_size>48000: raise WorkflowError("标准文件过大。")
            repo_rules=[p for p in plan["public_files"] if PurePosixPath(p).name in ("AGENTS.md","QUALITY.md","CONTRIBUTING.md","STANDARDS.md")]
            extra=blobs(repo,base,repo_rules)
            standards={"user":standard_cfg.read_text(encoding="utf-8"),"project":text_files(extra,extra),"machine_rules":load_policy(config)}
            rooms.check(standards);save(out/"standards.json",standards)
            stage="coordinator"
            symbols=public_index(repo,base,plan)
            save(out/"public-symbols.json",symbols)
            if retry_input is not None:
                from coordinator_strategy import contract_input
                if sha(canonical(contract_input(docs, standards, plan, symbols))) != retry_input:
                    raise WorkflowError("恢复前原单协调者输入发生变化。")
            report["coordinator_run"]={}
            contract=prepare_contract(rooms,docs,standards,plan,symbols,
                                      strategy=configured_strategy(config),trace=report["coordinator_run"],
                                      clarifications=report.get("clarifications"))
            save(out/"contract.json",contract)
            if contract["questions"]:
                report.update(status="needs_clarification",questions=contract["questions"])
            elif preview:
                from impact_preview import analyze
                stage="impact"
                original = blobs(repo,base,plan["snapshot_files"])
                result = analyze(plan,original,rooms,contract,out,base,automatic=automatic)
                if base_of(repo) != base:
                    raise WorkflowError("预览期间基线发生变化，请重新预览。")
                report.update(result)
            elif not plan["supported"] and not android:
                report.update(status="adapter_needed",reason=plan["reason"])
            else:
                stage="delivery"
                if android and execution.reproduce_first:
                    raise WorkflowError("Android 缺陷复现请使用设备维护或模块专用入口。")
                if android:
                    from android_bridge import run_android_job
                    result=run_android_job(repo,base,rooms,contract,standards,out,config,before_review=before_review,
                                           scope_request=title, symbols=symbols)
                else:
                    run = partial(run_generic,repo,base,plan,rooms,contract,standards,out,config,extension,
                                  before_review=before_review)
                    result=execution.run(run,out,rooms,meter,allow_retry=before_review is None)
                if base_of(repo)!=report.get("commit",base):raise WorkflowError("项目基线在本次验收期间变化。")
                report.update(result)
    except NotReproduced as exc:
        report.update(status="not_reproduced",reason=str(exc),baseline=read(out/"baseline"/"checks.json"))
    except Exception as exc:
        # Return only safe transport diagnostics. Prompts and private notes never belong in failures.
        msg=getattr(exc,"public_message",None) or (str(exc) if isinstance(exc,(ValueError,FileNotFoundError)) else type(exc).__name__)
        try:
            if rooms:rooms.check(msg)
        except WorkflowError:msg="私有资料边界检查失败。"
        report.update(status="blocked",failed_stage=getattr(rooms,"stage",stage) if stage=="delivery" else stage,reason=msg[:900])
    return seal_report(out,report,rooms,clarification_history)


def seal_report(out,report,rooms,clarification_history=None):
    if rooms: report.update(model_calls=rooms.calls,isolation=rooms.audit)
    if report.get("status")=="passed":
        names=["contract.json","project.json","public-symbols.json","sources.json","standards.json","evidence.json","review.json","change.patch"]
        if (out/"review-context.json").is_file(): names.append("review-context.json")
        if clarification_history: names.append("clarifications.json")
        if report["profile"]!="android": names.extend(["developer.patch","tester.patch"])
        report["artifact_sha256"]={name:sha((out/name).read_bytes()) for name in names}
    save(out/"report.json",report)
    return report
