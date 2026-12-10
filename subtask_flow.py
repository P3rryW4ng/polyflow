"""Test and commit successive slices on a job-owned local feature branch."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import uuid

from common import WorkflowError, base_of, blobs, canonical, git, materialize, read, safe_path, save, sha
from archive_job import job_lock
from coordinator_strategy import configured_strategy
import managed_worktrees
import workflow


def _git(repo, *args, **kwargs):
    return git(repo, "--no-replace-objects", *args, **kwargs)


def _clean_base(tree, ref, parent, *, head=None):
    # Keep the feature ref separate from every checked-out branch, including main.
    checked_out = _git(tree, "worktree", "list", "--porcelain", "-z").stdout.split(b"\0")
    if (b"branch " + ref.encode() in checked_out
            or _git(tree, "symbolic-ref", "-q", "HEAD", check=False).returncode != 1
            or _git(tree, "symbolic-ref", "-q", ref, check=False).returncode != 1
            or _git(tree, "rev-parse", "--verify", ref).stdout.decode().strip() != parent
            or _git(tree, "rev-parse", "--verify", "HEAD").stdout.decode().strip() != (head or parent)
            or _git(tree, "status", "--porcelain", "-z", "--untracked-files=all", "--ignored=matching").stdout):
        raise WorkflowError("工作树、暂存区或任务分支已变化，已停止创建后续提交。")


def _patched_tree(tree, parent, patch):
    # The private index never stages the operator's files. Apply the exact tested
    # patch to its original parent and compare every changed blob before publishing.
    with tempfile.TemporaryDirectory(prefix="polyflow-index-") as scratch:
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(GIT_INDEX_FILE=str(Path(scratch) / "index"), GIT_CONFIG_GLOBAL=os.devnull,
                   GIT_CONFIG_NOSYSTEM="1", GIT_LITERAL_PATHSPECS="1")
        def index_git(*args, data=None):
            proc = subprocess.run(["git", "-C", str(tree), "--no-replace-objects", "-c", "core.hooksPath=" + os.devnull,
                                   "-c", "core.fsmonitor=false", *args], env=env, input=data,
                                  capture_output=True, timeout=65)
            if proc.returncode:
                raise WorkflowError("无法从已测试的补丁创建独立提交：" + args[0])
            return proc.stdout
        index_git("read-tree", parent)
        index_git("apply", "--cached", "--whitespace=nowarn", "-", data=patch)
        return index_git("write-tree").decode().strip()


def _commit_tree(repo, tree, parents, title):
    parent_args = [arg for parent in parents for arg in ("-p", parent)]
    return _git(repo, "-c", "user.name=Polyflow", "-c", "user.email=polyflow@localhost",
                "-c", "commit.gpgSign=false", "commit-tree", tree, *parent_args,
                "-F", "-", data=(title + "\n").encode()).stdout.decode().strip()


def _checkpoint(tree, ref, parent, title, patch, postimages):
    _clean_base(tree, ref, parent)
    tree_id = _patched_tree(tree, parent, patch)
    oid = _commit_tree(tree, tree_id, [parent], title)
    changed = _git(tree, "diff", "--no-renames", "--name-only", "-z", parent, oid, "--").stdout
    paths = {safe_path(p.decode()) for p in changed.split(b"\0") if p}
    if not paths or paths != set(postimages):
        raise WorkflowError("提交文件集合与实际通过测试的变更不符。")
    if any(sha(data) != postimages[p] for p, (data, _) in blobs(tree, oid, paths).items()):
        raise WorkflowError("提交内容与已测试文件不一致。")
    _clean_base(tree, ref, parent)
    _git(tree, "update-ref", "--no-deref", ref, oid, parent)
    return oid


def _new_branch(job, config, branch):
    repo = Path(config["workspace"]).resolve(strict=True)
    base = base_of(repo)
    if _git(repo, "for-each-ref", "--count=1", "--format=%(refname)", "refs/replace").stdout:
        raise WorkflowError("项目含 Git 替代对象，无法固定子任务的原始版本。")
    ref = "refs/heads/" + branch
    if _git(repo, "show-ref", "--verify", "--quiet", ref, check=False).returncode == 0:
        raise WorkflowError("同名分支已存在，拒绝接管。")
    key = "subtasks"
    if key in managed_worktrees._load(job)["entries"]:
        raise WorkflowError("工作树用途 subtasks 已被占用。")
    registered = managed_worktrees.create(job, config, key)
    tree = Path(registered["path"])
    if base != registered["base_commit"]:
        raise WorkflowError("任务开始时项目基线已变化。")
    _git(tree, "update-ref", "--no-deref", ref, base, "0" * len(base))
    _clean_base(tree, ref, base)
    return tree, ref, base


def _step_tests(evidence):
    if "candidate" in evidence:
        return {"baseline": evidence["baseline"]["status"], "candidate": evidence["candidate"]["status"],
                "executed": evidence["candidate"]["executed"], "declared": evidence["tests"]}
    return {"executed": sum(r.get("candidate", {}).get("executed", 0) for r in evidence["tasks"]),
            "tasks": evidence["checks"]["tasks"]}


def _step_evidence(folder, report):
    path = folder / "evidence.json"
    if not path.is_file() and report.get("profile") == "android" and report["status"] != "passed":
        path = folder / "android/gradle-evidence.json"
    if not path.is_file() and report["status"] != "passed":
        return None
    data = path.read_bytes()
    evidence = json.loads(data)
    if report["status"] == "passed" and (sha(data) != report["artifact_sha256"]["evidence.json"]
            or sha(canonical(evidence)) != report["evidence_id"]):
        raise WorkflowError("已通过的测试证据与评审绑定的版本不一致。")
    return evidence


def _android_suites(tree, commit, config, accepted, out, rooms):
    from android_bridge import ANDROID_MODULES
    sys.path.insert(0, str(ANDROID_MODULES))
    try:
        from android_discovery import discover
        from android_engine import gradle_phase, snapshot, task_plan
        # Seed from one approved task. The complete module graph, including
        # unaffected modules, comes from immutable build files in the final tree.
        seed = accepted[0]["tasks"][0]["module"]
        modules = discover(tree, commit, seed, [])["dependencies"]
        if not modules or len(modules) > 32:
            raise WorkflowError("Android 整体回归需要 1 至 32 个可识别模块。")
        class PublicResult:
            def check_public(self, result):
                rooms.check(result)
        for index, module in enumerate(sorted(modules), 1):
            plan = discover(tree, commit, module, [])
            _, direct = task_plan(plan)
            item = next((r for r in direct.values() if r["module"] == module), None)
            if item is None:
                raise WorkflowError("最终版本无法定位原模块：" + module)
            originals, *_ = snapshot(tree, commit, plan)
            rel = f"gradle/{index:02d}"
            with tempfile.TemporaryDirectory(prefix="polyflow-regression-") as scratch:
                result = gradle_phase(Path(scratch).resolve(), originals, item, config, out, rel, PublicResult())
            yield rel, result
    finally:
        sys.path.remove(str(ANDROID_MODULES))


def _generic_suite(tree, commit, config, out, fixed_test=None):
    from extensions import route
    from project import inspect_project, run_checks
    plan, extension = route(tree, commit, inspect_project(tree, commit), config)
    if not plan["supported"]:
        raise WorkflowError("最终版本缺少已接入的整体回归入口。")
    with tempfile.TemporaryDirectory(prefix="polyflow-regression-") as scratch:
        work = Path(scratch).resolve()
        snapshot = blobs(tree, commit, plan["snapshot_files"])
        if fixed_test is not None:
            source, installed, digest = fixed_test
            fixture = blobs(tree, commit, [source])[source]
            if sha(fixture[0]) != digest or any(p.casefold() == installed.casefold() for p in snapshot):
                raise WorkflowError("合并提交改变了整体验收文件或占用了测试安装路径。")
            snapshot[installed] = fixture
        materialize(work, snapshot)
        runner = extension.run_checks if extension else run_checks
        yield "suite", runner(work, plan, out / "suite")


def _regression(tree, commit, config, accepted, out, profile, *, fixed_test=None, required_tests=()):
    from rooms import Rooms
    from workflow import executed_case_statuses
    rooms = Rooms(tree, config["roles"], config.get("private_root"))
    expected = {(test["source"], test["method"]) for test in required_tests}
    for evidence in accepted:
        if profile == "android":
            for task in evidence["checks"]["tasks"]:
                expected.update((task["task"], clazz, method) for clazz, method in task["declared_tests"])
            for task in evidence["tasks"]:
                expected.update((task["task"], c["class_name"], c["method_name"])
                                for c in task["candidate"]["cases"] if c["status"] == "passed")
        else:
            expected.update((test["source"], test["method"]) for test in evidence["tests"])
            expected.update((c["source"], c.get("class_name", ""), c["method_name"])
                            for c in evidence["candidate"]["cases"]
                            if c["status"] == "passed")
    suites = (_android_suites(tree, commit, config, accepted, out, rooms)
              if profile == "android" else _generic_suite(tree, commit, config, out, fixed_test))
    summary = {"profile": profile, "commit": commit, "status": "passed", "cases": [], "runs": [], "executed": 0}
    passed = set()
    for directory, result in suites:
        rooms.check(result)
        android = profile == "android"
        evidence_name = "gradle.json" if android else "checks.json"
        names = [evidence_name]
        if result.get("log") == ("gradle.log" if android else "check.log"):
            names.append(result["log"])
        checksums = dict(result.get("xml_sha256", {}))
        if result.get("case_artifact"):
            checksums[result["case_artifact"]] = result["case_artifact_sha256"]
        names.extend(checksums)
        hashes = {}
        for name in names:
            if Path(safe_path(name)).name != name:
                raise WorkflowError("回归文件名称无效。")
            artifact = out / directory / name
            if artifact.resolve() != artifact or artifact.stat().st_nlink != 1:
                raise WorkflowError("回归产物不能经过链接。")
            digest = sha(artifact.read_bytes())
            if name in checksums and digest != checksums[name]:
                raise WorkflowError("整体回归原始用例已更改。")
            hashes[name] = digest
        row = {k: result[k] for k in ("status", "executed", "failures", "skipped")}
        row.update(dir=directory, artifacts=hashes)
        if android:
            row["task"] = result["task"]
        summary["runs"].append(row)
        summary["executed"] += row["executed"]
        if profile == "python-unittest":
            statuses = executed_case_statuses(result["cases"], profile)
            passed.update(key for key,status in statuses.items() if status == "passed")
        for case in result["cases"]:
            identity = ((result["task"], case["class_name"], case["method_name"]) if android
                        else (case["source"], case["method_name"]))
            if case["status"] == "passed":
                if profile != "python-unittest":
                    passed.add(identity)
                if not android:
                    passed.add((case["source"], case.get("class_name", ""), case["method_name"]))
            summary["cases"].append({**case, **({"task": result["task"]} if android else {})})
        if row["status"] != "passed" or row["failures"] or not row["executed"]:
            summary["status"] = "failed"
    summary["missing_cases"] = [list(case) for case in sorted(expected - passed)]
    if summary["missing_cases"] or not summary["executed"]:
        summary["status"] = "failed"
    if fixed_test is not None:
        source, installed, digest = fixed_test
        cases = [c for c in summary["cases"] if c["source"] == installed]
        summary["integration_test"] = {"source": source, "installed_path": installed, "sha256": digest, "cases": cases}
        if not cases or any(case["status"] != "passed" for case in cases):
            summary["status"] = "failed"
    save(out / "summary.json", summary)
    return summary


def run_subtasks(job, config, title, files, subtasks, *, meter=None):
    """Run once in the job's worker. Reconnection reads the journal and starts no second batch."""
    job = Path(job)
    if str(uuid.UUID(job.name)) != job.name:
        raise WorkflowError("子任务需要有效的任务编号。")
    out = job / "artifacts"
    journal = out / "subtasks.json"
    branch = "polyflow/" + job.name
    repo = Path(config["workspace"]).resolve(strict=True)
    strategy = configured_strategy(config)
    progress = {"status": "running", "workspace_id": sha(str(repo).encode()), "branch": branch, "steps": [],
                "coordinator_strategy": strategy}
    with job_lock(job):
        # A second process can observe the existing job, never repeat a partially
        # completed commit or take over a branch after a crash.
        if out.exists():
            if journal.is_file() and journal.resolve() == journal:
                return read(journal)
            raise WorkflowError("子任务交付目录已存在，请检查原作业。")
        out.mkdir(mode=0o700)
        save(journal, progress)
    try:
        if (not isinstance(subtasks, list) or not 1 <= len(subtasks) <= 12
                or any(not isinstance(s,str) or not s.strip() or len(s) > 2000 for s in subtasks)):
            raise WorkflowError("请提供 1 至 12 条非空子任务，每条不超过 2000 字。")
        docs = workflow.sources_for(config, title, files)
        attachments = [doc for doc in docs if doc["name"] != "主窗口"]
        with job_lock(job):
            tree, ref, base = _new_branch(job, config, branch)
        progress.update(base_commit=base, final_commit=base)
        child_config = {**config, "workspace": str(tree), "coordinator_strategy": strategy}
        accepted = []
        for index, task in enumerate(subtasks, 1):
            parent = progress["final_commit"]
            _clean_base(tree, ref, parent)
            folder = out / "steps" / f"{index:02d}"
            step = {"title": task, "artifact_dir": str(folder.relative_to(out)), "parent_commit": parent,
                    "status": "running", "coordinator_strategy": strategy}
            progress["steps"].append(step)
            save(journal, progress)
            child_docs = [{"name": "主窗口", "sha256": sha(task.encode()), "parent_request_background": title,
                           "segments": [{"id": "chat", "text": task}], "warnings": []}, *attachments]

            def checkpoint(base_commit, patch, postimages):
                if base_commit != parent or "commit" in step:
                    raise WorkflowError("子任务提交偏离父版本或被重复调用。")
                oid = _checkpoint(tree, ref, parent, task, patch, postimages)
                step.update(commit=oid, status="awaiting_review")
                progress["final_commit"] = oid
                save(journal, progress)
                _git(tree, "checkout", "--detach", "--no-overwrite-ignore", "-q", oid, "--")
                _clean_base(tree, ref, oid)
                return {"commit": oid, "parent_commit": parent}

            if meter is not None:
                meter.step = index
            report = workflow.run_job(child_config, task, [], folder, checkpoint=checkpoint, source_docs=child_docs, meter=meter)
            report_bytes = (folder / "report.json").read_bytes()
            if json.loads(report_bytes) != report:
                raise WorkflowError("子任务报告与执行返回的版本不一致。")
            step["report_sha256"] = sha(report_bytes)
            step["status"] = report["status"]
            progress["profile"] = report.get("profile")
            review_path = folder / "review.json"
            if report["status"] == "passed" or review_path.is_file():
                review_bytes = review_path.read_bytes()
                if report["status"] == "passed" and sha(review_bytes) != report["artifact_sha256"]["review.json"]:
                    raise WorkflowError("评审意见与子任务报告绑定的版本不一致。")
                step["review"] = json.loads(review_bytes)
            evidence = _step_evidence(folder, report)
            if evidence is not None:
                step["tests"] = _step_tests(evidence)
            if report["status"] != "passed":
                progress.update(status=report["status"], reason=report.get("reason", ""), questions=report.get("questions",[]))
                for key in ("failed_stage","failure_kind","evidence_passed","review_passed"):
                    if key in report:
                        progress[key] = report[key]
                break
            if (report.get("commit") != step.get("commit") or not step.get("commit")
                    or step["review"].get("commit") != step["commit"]
                    or step["review"].get("approved") is not True or step["review"].get("standards_met") is not True
                    or report.get("parent_commit") != parent or not report.get("review_passed")
                    or not report.get("evidence_passed")):
                raise WorkflowError("子任务提交、测试和评审回执版本不一致。")
            accepted.append(evidence)
            step.update(changed_sources=report["changed_sources"], changed_tests=report["changed_tests"])
            save(journal, progress)
        else:
            final = progress["final_commit"]
            _clean_base(tree, ref, final)
            regression = _regression(tree, final, child_config, accepted, out / "regression", progress["profile"])
            _clean_base(tree, ref, final)
            progress.update(final_regression=regression,
                            final_regression_sha256=sha((out / "regression/summary.json").read_bytes()),
                            status="subtasks_passed" if regression["status"] == "passed" else "regression_failed")
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError) as exc:
        progress.update(status="blocked", reason=str(exc) if isinstance(exc, WorkflowError) else
                        "分次提交未能完成，请检查本地运行环境与原始证据。")
    save(journal, progress)
    return progress
