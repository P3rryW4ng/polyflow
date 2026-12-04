"""Split into two independently tested siblings, then qualify their merge."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path, PurePosixPath
import subprocess

from archive_job import _data, job_lock
from common import HERE, STR, WorkflowError, array, base_of, blobs, canonical, obj, read, save, sha, text_files, utc_now
from coordinator_strategy import COORD_GUIDE, _checked_contract, contract_schema
import managed_worktrees
from policy import load_policy
from project import inspect_project
from provider_common import ModelCallError
from rooms import Rooms
from semantics import public_index
from subtask_flow import _checkpoint, _clean_base, _git, _regression, _step_tests
import workflow


TASKS = ("A", "B")
INTEGRATION_SOURCE = "integration/test_delivery.py"
INTEGRATION_TARGET = "tests/test_polyflow_integration.py"
JOURNAL = "dual-subtasks.json"
SPLIT_GUIDE = """
从主窗口和附件拆出恰好两项可独立实现、测试的子任务，均以同一个原始版本为基础。
每项按 A、B 编号，给出行为标题、验收项及逐字引文，尽量引用仅涉及该子任务的完整子句。
原话中各项要交付的行为、边界和保留条件均应覆盖。保留条件可以写入同一验收项的 verification_hint。
每个验收编号在整单内唯一。需要先完成另一项才能独立验证时，通过 depends_on 和 dependency_reason 说明。
不能合理拆为两项，或仍有会改变行为的问题时，在 questions 提出原因或澄清问题，可以返回空 tasks。
验收引用的 heading_path 从需求片段逐字取得，无标题路径时用空数组。
"""
TEST_GUIDANCE = """
独立分支要验证本组新增用例在原始基线上因缺少需求行为而出现断言失败，并在本组候选通过。
若验收新增公开模块或符号，在测试方法内验证可导入并可用，把基线上符合预期的缺失转换为断言失败，避免测试发现阶段报错。
"""
MERGE_REVIEW_GUIDE = """
此次 diff 从业务基线到合并提交，两个子提交均从该基线独立构建。请核对全部验收编号、完整实际差异、最终回归和固定整体验收。
review 的 commit、change_id、evidence_id 逐字返回。对仅在局部分支通过、整体验收未观察到的行为不得放行。
"""


def _split(rooms, docs, plan, standards, symbols):
    fields = deepcopy(contract_schema(docs, [])["properties"]["acceptance"])
    evidence = fields["items"]["properties"]["evidence"]
    evidence["items"] = obj({**evidence["items"]["properties"], "heading_path": array(STR)})
    task_id = {"type": "string", "enum": list(TASKS)}
    schema = obj({"tasks": array(obj({"id": task_id, "title": STR, "acceptance": fields,
                                     "depends_on": array(task_id), "dependency_reason": STR})),
                  "questions": array(STR)})
    split = rooms.call("coordinator", {"role_contract": COORD_GUIDE + SPLIT_GUIDE,
                                       "requirement_sources": docs, "standards": standards,
                                       "project": {k: plan[k] for k in ("profile", "modules", "evidence")},
                                       "public_symbols": symbols}, schema)
    questions = split["questions"]
    if any(not question.strip() for question in questions):
        raise WorkflowError("拆单返回了空白的澄清问题。")
    tasks = sorted(split["tasks"], key=lambda task: task["id"])
    if not tasks and questions:
        return tasks, questions
    if [task["id"] for task in tasks] != list(TASKS) or len({task["title"].strip() for task in tasks}) != 2:
        raise WorkflowError("拆单必须返回两个编号和标题各异的子任务。")
    seen = set()
    for task in tasks:
        title, dependencies = task["title"].strip(), task["depends_on"]
        if (not title or len(title) > 2000 or task["id"] in dependencies or len(dependencies) > 1
                or (dependencies and not task["dependency_reason"].strip())):
            raise WorkflowError("子任务标题或依赖说明无效。")
        contract = {"summary": title, "acceptance": task.pop("acceptance"), "questions": [], "bindings": [], "terms": []}
        # Validate per-row references; coverage of attachments is checked across both tasks below.
        used = {item["ref"] for row in contract["acceptance"] for item in row["evidence"]}
        scoped = [doc for doc in docs if doc["name"] == "主窗口"
                  or any(segment["id"] in used for segment in doc["segments"])]
        checked = _checked_contract(contract, scoped, symbols)
        ids = {row["id"] for row in checked["acceptance"]}
        if seen & ids:
            raise WorkflowError("两个子任务的验收编号必须互不重复。")
        seen.update(ids)
        task["contract"] = checked
    used = {ref for task in tasks for row in task["contract"]["acceptance"] for ref in row["refs"]}
    if not questions and any(doc["name"] != "主窗口" and not used.intersection(s["id"] for s in doc["segments"]) for doc in docs):
        raise WorkflowError("拆单遗漏了需求附件。")
    return tasks, questions


def _public_calls(rooms):
    rows = []
    attempts = {}
    for operation in rooms.calls:
        role = operation["role"]
        attempts[role] = attempts.get(role, 0) + 1
        row = {key: operation[key] for key in ("role", "backend", "requested_model", "inputs",
                                                "private_marker_sha256", "foreign_markers")}
        row.update(task=rooms.scope, instance=f"{rooms.scope}:{role}", attempt=attempts[role])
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
            {**config, "workspace": str(tree), "require_red": True}, tester_guidance=TEST_GUIDANCE)
        save(out / "evidence.json", evidence)
        step.update(tests=_step_tests(evidence), evidence_id=sha(canonical(evidence)),
                    evidence_sha256=sha((out / "evidence.json").read_bytes()),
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


def _merge(tree, base, parents):
    result = _git(tree, "merge-tree", "--write-tree", "--messages", *parents, check=False)
    if result.returncode:
        if result.returncode != 1:
            raise WorkflowError("Git 无法计算两个子提交的合并树。")
        messages = [line for line in result.stdout.decode().splitlines() if line.startswith("CONFLICT ")]
        return None, messages or ["Git 报告两个子提交发生合并冲突。"]
    tree_id = result.stdout.decode().splitlines()[0]
    commit = _git(tree, "-c", "user.name=Polyflow", "-c", "user.email=polyflow@localhost",
                  "-c", "commit.gpgSign=false", "commit-tree", tree_id, "-p", parents[0], "-p", parents[1],
                  "-m", "Integrate Polyflow subtasks").stdout.decode().strip()
    if (_git(tree, "rev-list", "--parents", "-n", "1", commit).stdout.decode().split() != [commit, *parents]
            or _git(tree, "merge-base", *parents).stdout.decode().strip() != base):
        raise WorkflowError("合并提交的父提交或共同基线不一致。")
    return commit, []


def _check_regression_files(out, regression, summary_bytes):
    if _data(out / "summary.json") != summary_bytes:
        raise WorkflowError("送审的整体回归摘要已改变。")
    for run in regression["runs"]:
        for name, digest in run["artifacts"].items():
            if sha(_data(out / run["dir"] / name)) != digest:
                raise WorkflowError("送审的整体回归原始证据已改变。")


def _finish_merge(out, progress, repo, tree, ref, config, rooms, base, parents, accepted, fixture, docs, standards):
    commit, conflicts = _merge(tree, base, parents)
    rooms.check(conflicts)
    if commit is None:
        progress.update(status="merge_conflict", reason="两个子提交无法自动合并。", conflicts=conflicts)
        return
    _git(tree, "checkout", "--detach", "--no-overwrite-ignore", "-q", commit, "--")
    _clean_base(tree, ref, base, head=commit)
    progress.update(merge_commit=commit, merge_parents=parents, failed_stage="regression")
    save(out / JOURNAL, progress)
    regression_dir = out / "regression"
    regression = _regression(tree, commit, config, accepted, regression_dir, "python-unittest",
                             fixed_test=(INTEGRATION_SOURCE, INTEGRATION_TARGET, sha(fixture)))
    summary_bytes = _data(regression_dir / "summary.json")
    if read(regression_dir / "summary.json") != regression:
        raise WorkflowError("回归摘要与被测合并提交不一致。")
    progress.update(final_regression=regression, final_regression_sha256=sha(summary_bytes))
    if regression["status"] != "passed":
        progress.update(status="regression_failed", reason="合并提交未通过整体回归或固定整体验收。")
        return

    progress["failed_stage"] = "reviewer"
    contract = {"summary": "；".join(task["title"] for task in progress["split"]),
                "acceptance": [row for task in progress["split"] for row in task["contract"]["acceptance"]],
                "questions": [], "bindings": [], "terms": []}
    patch = workflow.checkpoint_diff(tree, base, commit).encode()
    change_id = sha(canonical([base, sha(patch), contract, standards]))
    evidence = {"base_commit": base, "candidate_commit": commit, "merge_parents": parents, "patch_sha256": sha(patch),
                "change_id": change_id, "regression_sha256": sha(summary_bytes), "regression": regression,
                "fixed_test_source": fixture.decode(), "branches": [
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
                "commit": commit, "parent_commit": base, "merge_parents": parents, "role_contract": MERGE_REVIEW_GUIDE,
                "change_id": change_id, "evidence_id": evidence_id, "test_evidence": evidence},
        workflow.review_schema(contract, change_id, evidence_id, commit),
        repo=repo, base=base, patch=patch, production_paths=inspect_project(tree, commit)["production_files"],
        audit_path=out / "review-context.json", merge_parents=parents)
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


def run_dual_subtasks(job, config, title, files, concurrency, *, meter=None):
    out = job / "artifacts"
    branch = "polyflow/" + job.name
    ref = "refs/heads/" + branch
    progress = {"status": "running", "concurrency": concurrency, "branch": branch, "steps": [],
                "rework_rounds": 0, "rework_limit": 0, "technical_retries": 0, "started_at": utc_now()}
    with job_lock(job):
        if out.exists():
            return read(out / JOURNAL)
        out.mkdir(mode=0o700)
        save(out / JOURNAL, progress)
    rooms = None
    try:
        repo = Path(config["workspace"]).resolve(strict=True)
        base = base_of(repo)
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
        docs = workflow.sources_for(config, title, files)
        rules = [p for p in plan["public_files"]
                 if PurePosixPath(p).name in ("AGENTS.md", "QUALITY.md", "CONTRIBUTING.md", "STANDARDS.md")]
        standards_path = Path(config.get("standards", HERE / "standards.md"))
        if standards_path.stat().st_size > 48000:
            raise WorkflowError("标准文件过大。")
        standards = {"user": standards_path.read_text(encoding="utf-8"),
                     "project": text_files(blobs(repo, base, rules), rules), "machine_rules": load_policy(config)}
        rooms = Rooms(repo, config["roles"], config.get("private_root"), meter=meter, scope="job")
        branch_rooms = {key: Rooms(repo, config["roles"], config.get("private_root"), meter=meter, scope=key)
                        for key in TASKS}
        all_rooms = [rooms, *branch_rooms.values()]
        for room in all_rooms:
            room.foreign_markers = tuple(note["marker"] for peer in all_rooms if peer is not room for note in peer.notes.values())
        rooms.check([docs, standards, fixture.decode()])
        progress["failed_stage"] = "coordinator"
        tasks, questions = _split(rooms, docs, plan, standards, public_index(repo, base, plan))
        progress.update(split=tasks, questions=questions)
        save(out / "split.json", {"tasks": tasks, "questions": questions})
        if questions:
            progress["status"] = "needs_clarification"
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
            progress["steps"] = [step for step, _ in branches]
            if any(step["status"] != "passed" for step in progress["steps"]):
                failure = next(step for step in progress["steps"] if step["status"] != "passed")
                progress.update(status=failure["status"], reason=failure["reason"], failed_stage=failure["failed_stage"])
            else:
                _clean_base(integration, ref, base)
                for step, entry in zip(progress["steps"], jobs):
                    _clean_base(entry[1], entry[2], step["commit"])
                if base_of(repo) != base:
                    raise WorkflowError("独立分支执行期间业务基线已改变。")
                progress["failed_stage"] = "merge"
                _finish_merge(out, progress, repo, integration, ref, config, rooms, base,
                              [step["commit"] for step in progress["steps"]],
                              [evidence for _, evidence in branches], fixture, docs, standards)
    except (WorkflowError, ModelCallError, OSError, subprocess.SubprocessError) as exc:
        progress.update(status="blocked", reason=_safe_reason(exc))
    progress.update(ended_at=utc_now(), model_calls=_public_calls(rooms) if rooms is not None else [])
    save(out / JOURNAL, progress)
    return progress
