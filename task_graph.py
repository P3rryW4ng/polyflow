"""Schedule a frozen plan on isolated Git parents using the existing branch runner."""
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
from pathlib import Path

from archive_job import _data, job_lock
from common import WorkflowError, base_of, canonical, save, sha, utc_now
from dual_recovery import dependency_replay, merge_trees, resolve_conflicts
import graph_plan
from project import inspect_project
from subtask_flow import _clean_base, _commit_tree, _git, _step_tests
from workflow import checkpoint_diff


def verify_delivery(job, config, result):
    """Show the integrated branch as approved only while its tested identity holds."""
    from dual_subtasks import _check_regression_files
    attempt = result["integration"]["attempt"]
    folder = _artifacts(job/"artifacts", "evidence.json", attempt).parent
    repo = Path(config["workspace"])
    branch = "polyflow/" + job.name + ("" if attempt == 1 else f"-retry-{attempt}")
    tip = _git(repo, "rev-parse", "--verify", "refs/heads/" + branch).stdout.decode().strip()
    evidence = json.loads(_data(folder/"evidence.json"))
    review = json.loads(_data(folder/"review.json"))
    digest = sha(canonical(evidence))
    regression = evidence["regression"]
    summary = _data(folder/"regression"/"summary.json")
    if not (result["branch"] == branch and result["final_commit"] == tip == result["integration"]["commit"]
            == evidence["candidate_commit"] == regression["commit"] == review["commit"]
            and result["evidence_id"] == digest == review["evidence_id"]
            and result["review"] == review and review["approved"] is True and review["standards_met"] is True
            and review["change_id"] == evidence["change_id"] == result["change_id"]
            and result["plan_digest"] == evidence["task_graph"]["plan_digest"]
            and json.loads(summary) == result["final_regression"] == regression and regression["status"] == "passed"
            and sha(summary) == evidence["regression_sha256"] == result["final_regression_sha256"]
            and sha(_data(folder/"change.patch")) == evidence["patch_sha256"] == result["diff_sha256"]):
        raise WorkflowError("依赖任务的最终分支、回归或终审已发生变化。")
    _check_regression_files(folder/"regression", regression, summary)
    return folder


def _parents(repo, commit):
    return _git(repo, "rev-list", "--parents", "-n", "1", commit).stdout.decode().split()[1:]


def _ancestor(repo, older, newer):
    return _git(repo, "merge-base", "--is-ancestor", older, newer, check=False).returncode == 0


def _artifacts(out, key, attempt):
    if type(attempt) is not int or attempt < 1:
        raise WorkflowError("子任务轮次无效。")
    return out/key if attempt == 1 else out/f"retry-{attempt}"/key


def _verified(repo, out, step, parent):
    """Never reuse a success on the strength of its status string alone."""
    folder = _artifacts(out, step["id"], step["attempt"])
    commit = step["commit"]
    if step.get("replayed"):
        folder = folder/"dependency"
    raw = _data(folder/"evidence.json")
    evidence = json.loads(raw)
    if (step["status"] != "passed" or step["parent_commit"] != parent
            or _parents(repo, commit) != [parent] or evidence.get("base_commit") != parent
            or sha(raw) != step["evidence_sha256"] or sha(canonical(evidence)) != step["evidence_id"]
            or not evidence.get("gate") or evidence["candidate"]["status"] != "passed"
            or sha(checkpoint_diff(repo, parent, commit).encode()) != step["diff_sha256"]):
        raise WorkflowError("子任务提交、父版本或验收证据不一致。")
    return evidence


def _checkout(job, config, key, ref, base, parent):
    from dual_subtasks import _worktree
    with job_lock(job):
        tree = _worktree(job, config, key, ref, base)
        if base != parent:
            _git(tree, "checkout", "--detach", "--no-overwrite-ignore", "-q", parent, "--")
            _git(tree, "update-ref", "--no-deref", ref, parent, base)
            _clean_base(tree, ref, parent)
    return tree


def _combine(repo, base, parents, joins, out, rooms, resolve):
    """Merge only dependency tips. A proven runtime dependency can subsume a tip."""
    if not parents:
        return base
    tip = parents[0]
    for right in parents[1:]:
        if _ancestor(repo, right, tip):
            continue
        if _ancestor(repo, tip, right):
            tip = right
            continue
        pair = [tip, right]
        known = next((item for item in joins if item["parents"] == pair), None)
        if known:
            if _parents(repo, known["commit"]) != pair:
                raise WorkflowError("集成节点的父提交不一致。")
            tip = known["commit"]
            continue
        folder = out/f"join-{len(joins)+1}"
        folder.mkdir(parents=True)
        trial = merge_trees(repo, pair, folder)
        rooms.check(trial)
        row = {"parents":pair, "paths":trial["paths"], "exit_code":trial["exit_code"]}
        tree = trial["tree"]
        if trial["exit_code"]:
            tree, row["resolution"] = resolve(pair, trial, folder)
        tip = _commit_tree(repo, tree, pair, "Integrate dependency tips")
        joins.append({**row, "commit":tip})
    return tip


def _replay(repo, config, job_args, evidence, step, siblings, progress):
    """A failed consumer may follow an independently tested provider, on proof only."""
    from dual_subtasks import _public_calls
    task, tree, ref, rooms, parent, _, _, _, folder = job_args
    for provider in siblings:
        if provider["status"] != "passed" or provider["parent_commit"] != parent:
            continue
        replay = dependency_replay(repo, parent, provider, step, evidence, folder,
                                   folder/"dependency", config, rooms, task, tree, ref)
        if replay is None:
            continue
        comparison, accepted = replay
        save(folder/"dependency"/"comparison.json", comparison)
        progress["rework_rounds"] += 1
        progress.setdefault("recoveries", []).append(comparison)
        if accepted is None:
            step.update(status="dependency_failed", reason=comparison["reason"])
            return
        progress.setdefault("attempts", []).append(dict(step))
        step.pop("reason", None)
        step.pop("failed_stage", None)
        commit = comparison["commit"]
        step.update(status="passed", parent_commit=provider["commit"], commit=commit,
                    ended_at=utc_now(), replayed=True, added_dependency=provider["id"],
                    tests=_step_tests(accepted), evidence_id=sha(canonical(accepted)),
                    evidence_sha256=sha(_data(folder/"dependency"/"evidence.json")),
                    diff_sha256=sha(checkpoint_diff(repo, provider["commit"], commit).encode()),
                    model_calls=_public_calls(rooms))
        return


def execute(job, config, progress, repo, base, standards, docs, fixture, rooms, workers, repair):
    from dual_subtasks import JOURNAL, _contract, _finish_delivery, _run_branch
    out = job/"artifacts"
    tasks = progress["split"]
    waves = graph_plan.waves(tasks)
    by_id = {task["id"]:task for task in tasks}
    digest = sha(canonical([base, tasks, standards, docs, sha(fixture)]))
    if progress.setdefault("plan_digest", digest) != digest:
        raise WorkflowError("恢复时的需求、标准、任务计划或固定验收已改变。")
    attempt = progress["technical_retries"] + 1
    suffix = "" if attempt == 1 else f"-retry-{attempt}"
    branch = "polyflow/" + job.name + suffix
    ref = "refs/heads/" + branch
    progress.update(waves=waves, branch=branch, integration=graph_plan.integration(tasks),
                    failed_stage="setup")
    joins = progress.setdefault("joins", [])
    steps = {s["id"]:s for s in progress["steps"] if s["status"] == "passed"}
    accepted = {}

    def publish():
        progress["steps"] = [steps[key] for key in by_id if key in steps]
        save(out/JOURNAL, progress)

    def resolve(pair, trial, folder):
        common = _git(repo, "merge-base", *pair).stdout.decode().strip()
        progress["rework_rounds"] += 1
        return resolve_conflicts(repo, common, pair, trial, inspect_project(repo,common),
                                 standards, docs, _contract(tasks), repair, folder)

    def combine(ids):
        return _combine(repo, base, [steps[key]["commit"] for key in ids], joins,
                        out/("merges" + suffix), rooms, resolve)

    publish()
    for wave in waves:
        progress.update(failed_stage="checks", active_wave=wave)
        jobs, evidence, parents = {}, {}, {}
        for key in wave:
            task = by_id[key]
            parent = parents[key] = combine(task["depends_on"])
            if key in steps:
                continue
            child = ref + "-" + key
            tree = _checkout(job, config, key + suffix, child, base, parent)
            folder = _artifacts(out, key, attempt)
            folder.mkdir(parents=True)
            plan = inspect_project(tree, parent)
            if plan["profile"] != "python-unittest" or not plan["supported"]:
                raise WorkflowError("前置任务改变了受支持的测试入口。")
            jobs[key] = task, tree, child, workers[key], parent, plan, config, standards, folder
        publish()
        with ThreadPoolExecutor(max_workers=progress["concurrency"]) as pool:
            futures = {pool.submit(_run_branch,*args):key for key,args in jobs.items()}
            for future in as_completed(futures):
                key = futures[future]
                step, evidence[key] = future.result()
                step.update(attempt=attempt, worktree_key=key+suffix)
                steps[key] = step
                publish()
        if base_of(repo) != base:
            raise WorkflowError("依赖执行期间业务基线发生变化。")
        for key in wave:
            step = steps[key]
            if step["status"] == "needs_changes" and key in jobs:
                _replay(repo, config, jobs[key], evidence[key], step, [steps[k] for k in wave], progress)
                publish()
            if step["status"] != "passed":
                progress.update(status=step["status"], failed_stage=step["failed_stage"], reason=step["reason"])
                return
            parent = parents[key]
            if step.get("replayed"):
                provider = steps[step["added_dependency"]]
                if provider["parent_commit"] != parent:
                    raise WorkflowError("重排前的共同基线不一致。")
                parent = provider["commit"]
            accepted[key] = _verified(repo, out, step, parent)
    progress.pop("active_wave", None)
    progress["failed_stage"] = "merge"
    final = combine(progress["integration"]["depends_on"])
    parents = _parents(repo, final)
    tree = _checkout(job, config, "integration" + suffix, ref, base, base)
    extra = [test for row in joins for test in row.get("resolution", {}).get("tests", [])]
    graph = {"nodes":[{"id":key,"commit":step["commit"],"parent":step["parent_commit"]}
                      for key,step in steps.items()],
             "merges":[{"commit":row["commit"], "parents":row["parents"]} for row in joins],
             "plan_digest":digest}
    target = out if attempt == 1 else out/f"retry-{attempt}"
    target.mkdir(exist_ok=True)
    progress["integration"].update(status="running", started_at=utc_now(), attempt=attempt)
    publish()
    _finish_delivery(target, progress, repo, tree, ref, config, rooms, base, final,
                     list(accepted.values()), fixture, docs, standards,
                     parents=parents if len(parents)>1 else None,
                     preceding=parents[0] if len(parents)==1 else None, extra_tests=extra, graph=graph)
    progress["integration"].update(status=progress["status"], commit=final, ended_at=utc_now())
