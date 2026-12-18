"""Split into two independently tested siblings, then qualify their merge."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path, PurePosixPath
import subprocess

from archive_job import _data, job_lock
from common import HERE, WorkflowError, base_of, blobs, canonical, read, save, sha, text_files, utc_now
import graph_plan
from dual_recovery import dependency_replay, merge_trees, resolve_conflicts
import managed_worktrees
from policy import load_policy
from project import inspect_project
from provider_common import ModelCallError
from role_notes import rooms_for_job
from semantics import public_index
from subtask_flow import _checkpoint, _clean_base, _commit_tree, _git, _regression, _step_tests
import workflow


INTEGRATION_SOURCE = "integration/test_delivery.py"
INTEGRATION_TARGET = "tests/test_polyflow_integration.py"
JOURNAL = "dual-subtasks.json"
TEST_GUIDANCE = """
独立分支要验证本组新增用例在原始基线上因缺少需求行为而出现断言失败，并在本组候选通过。
若验收新增公开模块或符号，在测试方法内验证可导入并可用，把基线上符合预期的缺失转换为断言失败，避免测试发现阶段报错。
可在已有 Python 测试文件中追加本组用例，完整保留既有定义及语句。
"""
MERGE_REVIEW_GUIDE = """
此次 diff 从业务基线到最终集成提交。请核对全部验收编号、完整实际差异、最终回归、固定整体验收及适用的用户答复。
review 的 commit、change_id、evidence_id 逐字返回。对仅在局部分支通过、整体验收未观察到的行为不得放行。
"""


def _public_calls(rooms):
    rows = []
    attempts = {}
    for operation in rooms.calls:
        role = operation["role"]
        attempts[role] = attempts.get(role, 0) + 1
        row = {key: operation[key] for key in ("role", "backend", "requested_model", "inputs",
                                                "private_marker_sha256", "foreign_markers")}
        row.update(task=rooms.scope, instance=f"{rooms.scope}:{role}", attempt=operation.get("attempt", attempts[role]))
        row.update({key:operation[key] for key in ("strategy","failure_kind") if key in operation})
        receipt = operation.get("receipt")
        if receipt is not None:
            row.update({key: receipt[key] for key in ("model", "model_source", "usage", "reasoning_effort",
                                                      "turn_started_at", "turn_ended_at", "reachable_mcp_services")
                        if key in receipt})
            if receipt.get("thread_id"):
                row["thread_sha256"] = sha(receipt["thread_id"].encode())
        rows.append(row)
    return rows


def _worktree(job, config, key, ref, base):
    if key in managed_worktrees._load(job)["entries"]:
        raise WorkflowError("工单工作树用途已被占用。")
    entry = managed_worktrees.create(job, config, key)
    tree = Path(entry["path"])
    if entry["base_commit"] != base:
        raise WorkflowError("登记工作树时业务基线已变化。")
    _git(tree, "update-ref", "--no-deref", ref, base, "0" * len(base))
    _clean_base(tree, ref, base)
    return tree


def _run_branch(task, tree, ref, rooms, base, plan, config, standards, out):
    step = {"id": task["id"], "title": task["title"], "parent_commit": base, "worktree_key": task["id"],
            "branch": ref.removeprefix("refs/heads/"), "started_at": utc_now(), "status": "blocked"}
    evidence = None
    try:
        _clean_base(tree, ref, base)
        _, patch, production, tests, evidence = workflow.check_generic(
            tree, base, plan, rooms, task["contract"], standards, out,
            {**config, "workspace": str(tree), "require_red": True}, tester_guidance=TEST_GUIDANCE, extend_tests=True)
        save(out / "evidence.json", evidence)
        step.update(tests=_step_tests(evidence), evidence_id=sha(canonical(evidence)),
                    evidence_sha256=sha((out / "evidence.json").read_bytes()),
                    patch_sha256=sha(patch), candidate_log_sha256=sha(_data(out / "candidate/check.log")),
                    changed_sources=sorted(production), changed_tests=sorted(tests))
        if not evidence["gate"]:
            step.update(status="needs_changes", failed_stage="checks", reason="独立分支未观察到所需的基线失败和候选通过。")
        elif any(path.casefold() == INTEGRATION_TARGET.casefold() for path in tests):
            raise WorkflowError("独立分支占用了整体验收的测试安装路径。")
        else:
            rooms.stage = "checkpoint"
            verified = workflow.checkpoint_review(
                tree, base, lambda parent, patch_bytes, images: _branch_checkpoint(tree, ref, parent, task["title"],
                                                                                   patch_bytes, images),
                {}, patch, {**production, **tests})
            step.update(status="passed", commit=verified["commit"], diff_sha256=sha(verified["diff"].encode()))
    except (WorkflowError, ModelCallError, OSError, subprocess.SubprocessError) as exc:
        step.update(reason=_safe_reason(exc), failed_stage=getattr(rooms, "stage", "setup"))
    step.update(ended_at=utc_now(), model_calls=_public_calls(rooms))
    save(out / "branch.json", step)
    return step, evidence


def _branch_checkpoint(tree, ref, base, title, patch, images):
    commit = _checkpoint(tree, ref, base, title, patch, images)
    _git(tree, "checkout", "--detach", "--no-overwrite-ignore", "-q", commit, "--")
    _clean_base(tree, ref, commit)
    return {"parent_commit": base, "commit": commit}


def _safe_reason(exc):
    if isinstance(exc, WorkflowError):
        return str(exc)
    return getattr(exc, "public_message", "本地执行失败，请核对运行环境与工单产物。")


def _check_regression_files(out, regression, summary_bytes):
    if _data(out / "summary.json") != summary_bytes:
        raise WorkflowError("送审的整体回归摘要已改变。")
    for run in regression["runs"]:
        for name, digest in run["artifacts"].items():
            if sha(_data(out / run["dir"] / name)) != digest:
                raise WorkflowError("送审的整体回归原始证据已改变。")


def _contract(tasks):
    return {"summary": "；".join(task["title"] for task in tasks),
            "acceptance": [row for task in tasks for row in task["contract"]["acceptance"]],
            "questions": [], "bindings": [], "terms": []}


def _finish_delivery(out, progress, repo, tree, ref, config, rooms, base, commit, accepted,
                     fixture, docs, standards, *, parents=None, preceding=None, extra_tests=(), graph=None):
    lineage = {"merge_parents": parents} if parents is not None else {"preceding_commit": preceding}
    if graph is not None:
        lineage["task_graph"] = graph
    _git(tree, "checkout", "--detach", "--no-overwrite-ignore", "-q", commit, "--")
    _clean_base(tree, ref, base, head=commit)
    progress.update(candidate_commit=commit, failed_stage="regression", **lineage)
    if parents is not None:
        progress["merge_commit"] = commit
    save(out / JOURNAL, progress)
    regression_dir = out / "regression"
    regression = _regression(tree, commit, config, accepted, regression_dir, "python-unittest",
                             fixed_test=(INTEGRATION_SOURCE, INTEGRATION_TARGET, sha(fixture)),
                             required_tests=extra_tests)
    summary_bytes = _data(regression_dir / "summary.json")
    if read(regression_dir / "summary.json") != regression:
        raise WorkflowError("回归摘要与被测合并提交不一致。")
    progress.update(final_regression=regression, final_regression_sha256=sha(summary_bytes))
    if regression["status"] != "passed":
        progress.update(status="regression_failed", reason="合并提交未通过整体回归或固定整体验收。")
        return

    progress["failed_stage"] = "reviewer"
    contract = _contract(progress["split"])
    patch = workflow.checkpoint_diff(tree, base, commit).encode()
    change_id = sha(canonical([base, sha(patch), contract, standards]))
    evidence = {"base_commit": base, "candidate_commit": commit, "patch_sha256": sha(patch), **lineage,
                "change_id": change_id, "regression_sha256": sha(summary_bytes), "regression": regression,
                "fixed_test_source": fixture.decode(), "recovery": progress.get("recovery"), "branches": [
                    {k: step[k] for k in ("id", "commit", "tests", "evidence_id", "evidence_sha256")}
                    for step in progress["steps"]]}
    _check_regression_files(regression_dir, regression, summary_bytes)
    rooms.check([patch.decode(), evidence])
    evidence_id = sha(canonical(evidence))
    save(out / "contract.json", contract)
    save(out / "evidence.json", evidence)
    (out / "change.patch").write_bytes(patch)
    evidence_bytes = _data(out / "evidence.json")
    review = workflow.review_with_sources(
        rooms, {"contract": contract, "standards": standards, "requirement_sources": docs, "diff": patch.decode(),
                "commit": commit, "parent_commit": base, **lineage, "role_contract": MERGE_REVIEW_GUIDE,
                "change_id": change_id, "evidence_id": evidence_id, "test_evidence": evidence},
        workflow.review_schema(contract, change_id, evidence_id, commit),
        repo=repo, base=base, patch=patch, production_paths=inspect_project(tree, commit)["production_files"],
        audit_path=out / "review-context.json", merge_parents=parents, preceding_commit=preceding)
    _check_regression_files(regression_dir, regression, summary_bytes)
    if (_data(out / "change.patch") != patch or _data(out / "evidence.json") != evidence_bytes
            or base_of(repo) != base or regression["commit"] != commit
            or workflow.checkpoint_diff(tree, base, commit).encode() != patch):
        raise WorkflowError("终审期间合并差异、业务基线或回归记录已变化。")
    approved = workflow.check_review(review, contract, change_id, evidence_id, commit)
    save(out / "review.json", review)
    progress.update(review=review, diff_sha256=sha(patch), change_id=change_id, evidence_id=evidence_id,
                    review_passed=approved, evidence_passed=True)
    if not approved:
        progress.update(status="needs_changes", reason=review["reason"])
        return
    _clean_base(tree, ref, base, head=commit)
    _git(tree, "update-ref", "--no-deref", ref, commit, base)
    progress.update(status="dual_subtasks_passed", final_commit=commit)
    del progress["failed_stage"]


def _complete_branches(out, progress, jobs, branches, repo, tree, ref, config, review_room,
                       repair_room, base, plan, standards, fixture, docs):
    steps = [step for step, _ in branches]
    progress["steps"] = steps
    save(out / JOURNAL, progress)
    _clean_base(tree, ref, base)
    for step, entry in zip(steps, jobs):
        _clean_base(entry[1], entry[2], step.get("commit", base))
    if base_of(repo) != base:
        raise WorkflowError("独立分支执行期间业务基线已改变。")

    failed = [i for i, step in enumerate(steps) if step["status"] != "passed"]
    accepted = [evidence for _, evidence in branches]
    if failed:
        idx = failed[0]
        consumer = steps[idx]
        progress.update(status=consumer["status"], reason=consumer["reason"], failed_stage=consumer["failed_stage"])
        if len(failed) != 1 or consumer["failed_stage"] != "checks":
            return
        provider = steps[1 - idx]
        task, checkout, child_ref, branch_room, *_ = jobs[idx]
        replay_dir = out / "dependency"
        try:
            result = dependency_replay(repo, base, provider, consumer, accepted[idx], out / consumer["id"],
                                       replay_dir, config, branch_room, task, checkout, child_ref)
        except (WorkflowError, ModelCallError, OSError, subprocess.SubprocessError) as exc:
            if not (replay_dir / "comparison.json").is_file():
                raise
            comparison = read(replay_dir / "comparison.json")
            result = {**comparison, "reason": _safe_reason(exc)}, None
        if result is None:
            return
        recovered, replay_evidence = result
        save(replay_dir / "comparison.json", recovered)
        progress.update(recovery=recovered, rework_rounds=1, attempts=list(steps))
        steps[idx] = {**consumer, "model_calls": _public_calls(branch_room)}
        if replay_evidence is None:
            progress.update(status="dependency_failed", reason=recovered["reason"])
            return
        accepted[idx] = replay_evidence
        steps[idx].pop("reason")
        steps[idx].pop("failed_stage")
        steps[idx].update(status="passed", parent_commit=provider["commit"], commit=recovered["commit"],
                          tests={**_step_tests(replay_evidence), "baseline_commit": base}, evidence_id=sha(canonical(replay_evidence)),
                          evidence_sha256=sha(_data(replay_dir / "evidence.json")),
                          diff_sha256=sha(workflow.checkpoint_diff(repo, provider["commit"], recovered["commit"]).encode()))
        progress.pop("reason")
        progress["status"] = "running"
        _finish_delivery(out, progress, repo, tree, ref, config, review_room, base, recovered["commit"],
                         accepted, fixture, docs, standards, preceding=provider["commit"])
        return

    progress["failed_stage"] = "merge"
    parents = [step["commit"] for step in steps]
    if _git(tree, "merge-base", *parents).stdout.decode().strip() != base:
        raise WorkflowError("两个子提交的共同基线与派单不一致。")
    merge = merge_trees(tree, parents, out)
    review_room.check(merge)
    changes = [set(step["changed_sources"]) | set(step["changed_tests"]) for step in steps]
    progress["merge_attempt"] = {**merge, "shared_paths": sorted(changes[0] & changes[1])}
    resolved = merge["tree"]
    extra_tests = ()
    if merge["exit_code"]:
        progress.update(rework_rounds=1, failed_stage="developer")
        save(out / JOURNAL, progress)
        try:
            resolved, recovery = resolve_conflicts(tree, base, parents, merge, plan, standards, docs,
                                                  _contract(progress["split"]), repair_room, out)
        except (WorkflowError, ModelCallError, OSError, subprocess.SubprocessError) as exc:
            progress.update(status="resolution_failed", reason=_safe_reason(exc),
                            failed_stage=getattr(repair_room, "stage", "developer"))
            return
        progress["recovery"] = {"kind": "git_conflict", **recovery}
        extra_tests = recovery["tests"]
    commit = _commit_tree(tree, resolved, parents, "Integrate Polyflow subtasks")
    _finish_delivery(out, progress, repo, tree, ref, config, review_room, base, commit,
                     accepted, fixture, docs, standards, parents=parents, extra_tests=extra_tests)


def run_dual_subtasks(job, config, title, files, concurrency, *, meter=None, answer=None, graph=False, retry=False):
    if type(concurrency) is not int or concurrency not in (1, 2) or (retry and not graph):
        raise WorkflowError("调度模式或并发度无效。")
    out = job / "artifacts"
    branch = "polyflow/" + job.name
    ref = "refs/heads/" + branch
    progress = {"status": "running", "concurrency": concurrency, "branch": branch, "steps": [],
                "rework_rounds": 0, "rework_limit": 1, "technical_retries": 0, "started_at": utc_now()}
    with job_lock(job):
        if out.exists() and (not retry or (out / JOURNAL).exists()):
            progress = json.loads(_data(out / JOURNAL))
            if retry:
                if not progress.get("graph") or concurrency != progress["concurrency"] or answer is not None:
                    raise WorkflowError("只有中断的同一依赖计划可以技术重试。")
                if progress["status"] not in ("blocked", "running"):
                    # The worker may have published the journal just before it died.
                    if progress["status"] == "dual_subtasks_passed":
                        from task_graph import verify_delivery
                        verify_delivery(job, config, progress)
                    return progress
                progress["technical_retries"] += 1
                save(out/f"interrupted-{progress['technical_retries']}.json", progress)
                progress.pop("reason",None)
            elif answer is None:
                return progress
            elif progress["status"] != "needs_clarification" or answer["question_id"] != progress["question_id"]:
                raise WorkflowError("答复没有对应本工单当前的澄清问题。")
            if graph and answer is not None:
                progress["pending_answer"] = answer
            progress["status"] = "running"
            progress.pop("ended_at", None)
        else:
            if answer is not None:
                raise WorkflowError("找不到待续办的工单。")
            if graph:
                progress.update(graph=True, rework_limit=None)
            if retry and out.exists() and any(out.iterdir()):
                raise WorkflowError("中断材料缺少计划回执，不能覆盖。")
            out.mkdir(mode=0o700, exist_ok=retry)
        save(out / JOURNAL, progress)
    rooms = repair_room = None
    prior_calls = progress.get("model_calls", [])
    try:
        repo = Path(config["workspace"]).resolve(strict=True)
        base = base_of(repo)
        if (answer is not None or retry) and "base_commit" in progress and base != progress["base_commit"]:
            raise WorkflowError("等待澄清期间业务基线已改变。")
        progress.update(base_commit=base, failed_stage="setup")
        if _git(repo, "for-each-ref", "--count=1", "--format=%(refname)", "refs/replace").stdout:
            raise WorkflowError("项目含 Git 替代对象，无法固定业务基线。")
        plan = inspect_project(repo, base)
        if plan["profile"] != "python-unittest" or config.get("adapters"):
            raise WorkflowError("双子任务模式目前需要内置 Python unittest 适配器。")
        try:
            fixture = blobs(repo, base, [INTEGRATION_SOURCE])[INTEGRATION_SOURCE][0]
        except WorkflowError:
            raise WorkflowError(f"业务基线须包含固定整体验收文件 {INTEGRATION_SOURCE}。") from None
        progress.update(profile=plan["profile"], integration_test={"path": INTEGRATION_SOURCE, "sha256": sha(fixture)})
        original = out / "original-sources.json"
        if answer is None and not (retry and "original_sources_sha256" in progress):
            docs = workflow.sources_for(config, title, files)
            save(original, docs)
            progress["original_sources_sha256"] = sha(_data(original))
        else:
            original_bytes = _data(original)
            if sha(original_bytes) != progress["original_sources_sha256"]:
                raise WorkflowError("等待澄清期间已固定的需求来源被修改。")
            docs = json.loads(original_bytes)
            decisions = progress.setdefault("clarifications", [])
            source_ref = f"answer-{len(decisions) + 1}"
            if pending := progress.pop("pending_answer", answer):
                decisions.append({**pending, "questions": progress["questions"], "source_ref": source_ref})
            for i, decision in enumerate(decisions, 1):
                text = decision["answer"]
                docs.append({"name": f"用户答复 {i}", "sha256": sha(text.encode()), "warnings": [],
                             "segments": [{"id": decision["source_ref"], "text": text}]})
        save(out / "sources.json", docs)
        rules = [p for p in plan["public_files"]
                 if PurePosixPath(p).name in ("AGENTS.md", "QUALITY.md", "CONTRIBUTING.md", "STANDARDS.md")]
        standards_path = Path(config.get("standards", HERE / "standards.md"))
        if standards_path.stat().st_size > 48000:
            raise WorkflowError("标准文件过大。")
        standards = {"user": standards_path.read_text(encoding="utf-8"),
                     "project": text_files(blobs(repo, base, rules), rules), "machine_rules": load_policy(config)}
        rooms = rooms_for_job(repo, config, meter=meter, scope="job")
        rooms.check([docs, standards, fixture.decode()])
        progress["failed_stage"] = "coordinator"
        earlier_questions = progress.get("questions", []) if answer is not None or retry else []
        if retry and progress.get("plan_digest"):
            tasks, questions = progress["split"], []
        else:
            tasks, questions = graph_plan.split(rooms, docs, plan, standards, public_index(repo, base, plan),
                                                earlier_questions, legacy=not graph)
            progress.update(split=tasks, questions=questions)
            round_number = len(progress.get("clarifications", []))
            save(out / (f"split-{round_number + 1}.json" if round_number else "split.json"),
                 {"tasks": tasks, "questions": questions})
        branch_rooms = {key: rooms_for_job(repo, config, meter=meter, scope=key)
                        for key in (t["id"] for t in tasks)}
        repair_room = rooms_for_job(repo, config, meter=meter, scope="resolution")
        all_rooms = [rooms, *branch_rooms.values(), repair_room]
        for room in all_rooms:
            room.foreign_markers = tuple(note["marker"] for peer in all_rooms if peer is not room for note in peer.notes.values())
        progress.pop("question_id", None)
        if questions:
            progress.update(status="needs_clarification", question_id=sha(canonical([job.name, round_number, questions])))
        elif graph:
            from task_graph import execute
            execute(job, config, progress, repo, base, standards, docs, fixture,
                    rooms, branch_rooms, repair_room)
        elif any(task["depends_on"] for task in tasks):
            progress.update(status="subtask_dependency", reason="；".join(t["dependency_reason"] for t in tasks if t["depends_on"]))
        else:
            progress["failed_stage"] = "setup"
            with job_lock(job):
                integration = _worktree(job, config, "integration", ref, base)
                jobs = []
                for task in tasks:
                    key = task["id"]
                    child_ref = f"{ref}-{key}"
                    checkout = _worktree(job, config, key, child_ref, base)
                    folder = out / key
                    folder.mkdir()
                    jobs.append((task, checkout, child_ref, branch_rooms[key], base, plan, config, standards, folder))
            progress["steps"] = [{"id": task["id"], "title": task["title"], "parent_commit": base,
                                  "worktree_key": task["id"], "status": "queued"} for task in tasks]
            save(out / JOURNAL, progress)
            with ThreadPoolExecutor(max_workers=concurrency) as pool:
                branches = list(pool.map(lambda args: _run_branch(*args), jobs))
            _complete_branches(out, progress, jobs, branches, repo, integration, ref, config, rooms,
                               repair_room, base, plan, standards, fixture, docs)
    except (WorkflowError, ModelCallError, OSError, subprocess.SubprocessError) as exc:
        progress.update(status="blocked", reason=_safe_reason(exc))
    calls = prior_calls + (_public_calls(rooms) if rooms is not None else [])
    progress.update(ended_at=utc_now(), model_calls=calls,
                    resolution_calls=progress.get("resolution_calls", []) + (_public_calls(repair_room) if repair_room is not None else []))
    save(out / JOURNAL, progress)
    return progress
