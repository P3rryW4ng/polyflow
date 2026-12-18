"""Preview or explicitly apply an accepted patch without staging workspace changes."""
from contextlib import ExitStack
import fcntl
import os
from pathlib import Path
import stat
import tempfile

from archive_job import _data, _json, job_lock
from common import HERE, WorkflowError, blobs, canonical, git, read, safe_path, save, sha
from policy import load_policy
from workspace import view


def _native_tree(source, report, evidence, patch):
    """Reconstruct the reviewed tree in a disposable Git database, including file modes."""
    tested = evidence["candidate"].get("tested_tree")
    if (not tested or evidence.get("tree", tested) != tested or not evidence.get("gate")
            or sha(canonical(evidence)) != report["evidence_id"]
            or evidence["base_commit"] != report["base_commit"]
            or evidence["change_id"] != report["change_id"]
            or evidence["candidate_commit"] != report["candidate_commit"]
            or evidence["patch_sha256"] != sha(patch)):
        raise WorkflowError("候选树或测试证据与当前版本不一致。")
    for phase in ("targeted", "candidate"):
        result = evidence[phase]
        if (result["status"] != "passed" or result.get("failures") != 0 or result.get("errors") != 0
                or result.get("tested_commit") != report["candidate_commit"] or result.get("tested_tree") != tested):
            raise WorkflowError("定向或全量测试未批准当前提交。")

    objects = git(source, "rev-parse", "--path-format=absolute", "--git-path", "objects").stdout.strip()
    object_format = git(source, "rev-parse", "--show-object-format").stdout.decode().strip()
    with tempfile.TemporaryDirectory(prefix="polyflow-apply-check-") as tmp:
        scratch = Path(tmp).resolve()
        git(scratch, "init", "--template=", "--object-format=" + object_format, "-q")
        (scratch/".git/objects/info/alternates").write_bytes(objects + b"\n")
        git(scratch, "read-tree", report["base_commit"])
        git(scratch, "apply", "--cached", "--whitespace=nowarn", "-", data=patch)
        tree = git(scratch, "write-tree").stdout.decode().strip()
        if tree != tested:
            raise WorkflowError("补丁生成的文件树不是已经测试的候选树。")
        final = blobs(scratch, tree, report["postimages"])
        if any(sha(content) != report["postimages"][name] for name,(content,_) in final.items()):
            raise WorkflowError("补丁生成的文件内容与验收记录不一致。")
        return {name: executable for name, (_, executable) in final.items()}


def _verified_patch(config, out, report):
    if report.get("workflow") == "impact-preview":
        raise WorkflowError("确认预览仅允许在隔离副本中开发，不能写回。")
    if report.get("status")!="passed" or not report.get("evidence_passed") or not report.get("review_passed"):
        raise WorkflowError("只可写回已测试且评审通过的交付。")
    if report["workspace_id"] != sha(str(Path(config["workspace"]).resolve()).encode()):
        raise WorkflowError("作业属于另一个工作目录。")
    required = {"contract.json", "project.json", "sources.json", "standards.json", "evidence.json", "review.json", "change.patch"}
    digests = report["artifact_sha256"]
    if not required.issubset(digests):
        raise WorkflowError("交付产物清单不完整。")
    # The saved manifest may also bind the native test plan, increment or Android resources.
    for name, digest in digests.items():
        if sha(_data(out/safe_path(name))) != digest:
            raise WorkflowError("公开交付材料已改变，请重新派单。")
    frozen_rules = _json(out/"standards.json")
    if (Path(config.get("standards",HERE/"standards.md")).read_text(encoding="utf-8")!=frozen_rules["user"]
            or load_policy(config)!=frozen_rules["machine_rules"]):
        raise WorkflowError("用户标准或硬性规则在派单后已改变，请重新验收。")
    evidence = _json(out/"evidence.json")
    profile = report["profile"]
    if profile=="android-maintenance":
        from android_maintenance import validate_delivery
        validate_delivery(out,report)
    elif profile=="android":
        for row in evidence["tasks"]:
            for phase in ("baseline","rejected","candidate"):
                if row.get(phase):
                    result=row[phase]
                    for name,digest in result["xml_sha256"].items():
                        xml=out/"android"/safe_path(result["artifact_dir"])/safe_path(name)
                        if sha(_data(xml))!=digest: raise WorkflowError("JUnit 原始报告已改变。")
    else:
        phases = ("baseline","candidate","targeted") if profile == "polyflow-native-unittest" and "targeted" in evidence else ("baseline","candidate")
        for phase in (*phases, "original") if "original" in evidence else phases:
            result=evidence[phase]
            if artifact:=result.get("case_artifact"):
                raw=out/phase/safe_path(artifact)
                if sha(_data(raw))!=result["case_artifact_sha256"]:
                    raise WorkflowError("测试用例的原始证据已改变。")
    patch = _data(out/"change.patch")
    review = _json(out/"review.json")
    if not report.get("candidate_commit") and not evidence.get("candidate_commit"):
        from delivery import validate_snapshot
        validate_snapshot(report, evidence, review, contract=_json(out/"contract.json"), standards=frozen_rules)
    if (not review.get("approved") or not review.get("standards_met") or
        review.get("change_id")!=report["change_id"] or review.get("evidence_id")!=report["evidence_id"] or
        sha(patch)!=report["patch_sha256"] or
        (profile == "polyflow-native-unittest" and "candidate_commit" in report
         and review.get("commit") != report["candidate_commit"])):
        raise WorkflowError("评审和补丁版本不一致。")
    if set(report["changed_sources"]+report["changed_tests"]) != set(report["postimages"]):
        raise WorkflowError("交付文件清单不符。")
    return patch, evidence


def _matches_files(folder, postimages, modes):
    for name, digest in postimages.items():
        path = folder / safe_path(name)
        if path.resolve() != path or not path.is_file() or sha(path.read_bytes()) != digest:
            return False
        if name in modes and bool(path.stat().st_mode & stat.S_IXUSR) != modes[name]:
            return False
    return True


def _check_native_preimages(folder, base, expected):
    # Git status can omit ignored files or paths marked assume-unchanged.
    tracked = git(folder, "ls-tree", "-r", "--name-only", "-z", base, "--", *expected).stdout
    names = [name.decode() for name in tracked.split(b"\0") if name]
    before = blobs(folder, base, names)
    if (any(os.path.lexists(folder / name) for name in set(expected) - set(names))
            or not _matches_files(folder, {n: sha(body) for n, (body, _) in before.items()},
                                  {n: executable for n, (_, executable) in before.items()})):
        raise WorkflowError("目标文件内容或权限与验收基线不一致。")


def apply_job(config, out, *, preview=False, target_workspace=None, receipts=None):
    out = Path(out).resolve(strict=True)
    report = _json(out/"report.json")
    patch, evidence = _verified_patch(config, out, report)
    native = report["profile"] == "polyflow-native-unittest" and report.get("version", 1) >= 2
    folder = Path(config["workspace"]).resolve(strict=True)
    if (target_workspace is None) != (receipts is None):
        raise WorkflowError("副本路径与写回回执目录需同时提供。")
    if target_workspace is not None:
        target = Path(target_workspace)
        if (not native or target.resolve(strict=True) != target or target == folder or not (target/".git").is_dir()
                or (target/".git").resolve() != target/".git"):
            raise WorkflowError("版本工单需要独立的 Git 副本。")
        def common_dir(repo):
            return Path(git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir").stdout.decode().strip()).resolve()
        if common_dir(target) != target/".git" or common_dir(target) == common_dir(folder):
            raise WorkflowError("目标副本不能共享原业务仓库的 Git 目录。")
        folder = target
    receipts = out if receipts is None else Path(receipts)
    expected = sorted(report["postimages"])
    is_repo = (folder/".git").exists()
    lockdir = Path(git(folder,"rev-parse","--absolute-git-dir").stdout.decode().strip()) if is_repo else out.parents[1]
    with ExitStack() as locks:
        locks.enter_context(job_lock(lockdir))
        # Older unversioned writers lock this file. Keep interoperability when writing.
        if not preview and (not native or target_workspace is None):
            old_lock = locks.enter_context((lockdir/("polyflow-"+report["workspace_id"][:16]+".lock")).open("a+b"))
            fcntl.flock(old_lock, fcntl.LOCK_EX)
        if is_repo and git(folder,"rev-parse","HEAD").stdout.decode().strip()!=report["base_commit"]:
            raise WorkflowError("工作区提交已经变化。")
        modes = _native_tree(folder, report, evidence, patch) if native else {}
        receipt = {"patch_sha256": report["patch_sha256"]}
        if native:
            receipt.update(candidate_commit=report["candidate_commit"], evidence_id=report["evidence_id"])
        elif report.get("rework_attempt"):
            receipt.update(candidate_id=report["change_id"], evidence_id=report["evidence_id"])
        started = False
        for name in ("applied.json", "applying.json"):
            marker = receipts/name
            if not os.path.lexists(marker):
                continue
            saved = _json(marker)
            if (not isinstance(saved, dict) or saved.get("patch_sha256") != receipt["patch_sha256"]
                    or ((native or "candidate_id" in receipt) and ("candidate_commit" in saved or "evidence_id" in saved or "candidate_id" in saved)
                        and any(saved.get(key) != value for key, value in receipt.items()))):
                raise WorkflowError("写回回执与当前验收版本不一致。")
            if _matches_files(folder, report["postimages"], modes):
                if not preview and name == "applying.json":
                    save(receipts/"applied.json", receipt)
                return {"status":"already_applied", "files":expected}
            if name == "applied.json":
                raise WorkflowError("已应用的文件后续发生变化，请重新派单。")
            started = True
        if native and git(folder,"status","--porcelain=v1","--untracked-files=all").stdout:
            raise WorkflowError("目标工作区已有改动，不能写回已验收补丁。")
        with view(folder) as (source,base,kind):
            if base!=report["base_commit"] or kind!=report["workspace_type"]:
                raise WorkflowError("工作区基线已变化，请重新派单。")
            args=[] if is_repo else ["--git-dir="+str(source/".git"),"--work-tree="+str(folder)]
            for name in expected:
                path=folder/safe_path(name)
                if path.resolve()!=path or (native and path.is_file() and path.stat().st_nlink!=1):
                    raise WorkflowError("写入路径含有链接。")
            if native:
                _check_native_preimages(folder, base, expected)
            stats=git(folder,*args,"apply","--numstat","-z","-",data=patch).stdout
            paths={safe_path(s.split(b"\t",2)[2].decode()) for s in stats.rstrip(b"\0").split(b"\0") if s}
            if paths!=set(expected):raise WorkflowError("实际补丁涉及未评审文件。")
            git(folder,*args,"apply","--check","-",data=patch)
            if preview:
                return {"status":"preview", "files":expected, "patch_sha256":report["patch_sha256"]}
            if not started:
                save(receipts/"applying.json",receipt)
            git(folder,*args,"apply","--whitespace=nowarn","-",data=patch)
            if not _matches_files(folder, report["postimages"], modes):
                raise WorkflowError("写回后的文件内容与所评审版本不一致。")
            save(receipts/"applied.json", receipt)
    return {"status":"applied","files":expected}
