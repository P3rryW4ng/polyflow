"""Release verification and explicit cleanup of one completed job's owned files."""
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import stat

from common import WorkflowError, canonical, git, project_binding, safe_path, sha
from coordinator_strategy import configured_strategy
import managed_worktrees
import lifecycle


PUBLIC = {"contract.json", "project.json", "sources.json", "standards.json", "evidence.json",
          "review.json", "change.patch"}
OPTIONAL = {"public-symbols.json", "developer.patch", "tester.patch", "review-context.json", "clarifications.json"}
ANDROID = {"task.json", "discovery.json", "change.patch", "production.patch", "tests.patch",
           "gradle-evidence.json", "review.json", "report.json"}
PHASES = ("baseline", "candidate")
INDEX = "archive.json"
# One reserved staging name. A crash before rename can leave a prefix of the
# deterministic next record here. Only that exact write can be resumed.
STAGE = ".archive.json.next"
SHA256 = re.compile(r"[a-f0-9]{64}")
COMMIT = re.compile(r"(?:[a-f0-9]{40}|[a-f0-9]{64})")


def _reject(message):
    raise WorkflowError(message)


def request_fingerprint(title, files, config, subtasks=None, android_maintenance=None, workflow="feature", automatic=False):
    fields = [title, files, project_binding(config)]
    if subtasks is not None:
        fields.append(subtasks)
    if android_maintenance is not None:
        fields.append({"android_maintenance":android_maintenance})
    if workflow != "feature":
        fields.append({"workflow": workflow})
    if automatic:
        fields.append({"automatic":True})
    return sha(canonical(fields))


@contextmanager
def job_lock(job):
    """The directory inode persists across cleanup. All foreground callers share it."""
    job = Path(job)
    if job.resolve() != job or not job.is_dir():
        _reject("找不到任务目录，或路径含有符号链接。")
    fd = os.open(job, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


@contextmanager
def _parent_fd(path):
    """Pin the parent inode, refusing symlinks at every component."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(path.anchor, flags)
    try:
        for component in path.parts[1:-1]:
            child = os.open(component, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def _regular(path):
    if path.parent.resolve() != path.parent:
        _reject("作业材料路径含有符号链接。")
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        _reject("作业材料含有链接或特殊文件：" + path.name)
    return info


def _data(path):
    expected = _regular(path)
    with _parent_fd(path) as parent:
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        with os.fdopen(fd, "rb") as stream:
            if not os.path.samestat(os.fstat(fd), expected):
                _reject("读取期间作业材料已被替换。")
            return stream.read()


def _json(path):
    return json.loads(_data(path))


def _record(job, config):
    path = job / INDEX
    if not os.path.lexists(path):
        return None
    record = _json(path)
    if (not isinstance(record, dict) or record.get("run_id") != job.name
            or record.get("phase") not in {"archiving", "archived"}
            or record.get("binding_sha256") != sha(canonical(project_binding(config)))
            or record.get("workspace_id") != sha(str(Path(config["workspace"]).resolve()).encode())
            or not COMMIT.fullmatch(str(record.get("release_commit")))
            or not SHA256.fullmatch(str(record.get("request_sha256")))
            or any(type(record.get(key)) is not int or record[key] < 0 for key in ("file_count", "byte_count"))):
        _reject("归档索引无效，或作业属于其他项目。")
    if "version" in record and (
            type(record["version"]) is not int or record["version"] < 2
            or record.get("writeback_state") != "applied"
            or not config.get("writeback_copy")
            or record.get("copy_binding_sha256") != sha(canonical(config["writeback_copy"]))
            or not SHA256.fullmatch(str(record.get("pending_sha256")))
            or not all(COMMIT.fullmatch(str(record.get(key))) for key in ("candidate_commit", "review_commit", "release_tree"))
            or record["candidate_commit"] != record["review_commit"]
            or not SHA256.fullmatch(str(record.get("evidence_id")))):
        _reject("版本归档索引与当前副本登记不一致。")
    if "review_attempt" in record and (
            "version" in record or type(record["review_attempt"]) is not int or record["review_attempt"] < 2
            or record.get("writeback_state") != "applied"
            or not all(SHA256.fullmatch(str(record.get(key))) for key in ("candidate_id", "evidence_id"))):
        _reject("Android 返工归档索引缺少验收版本。")
    return record


def _summary(record):
    from job_usage import UNAVAILABLE
    keys = ("run_id", "workspace_id", "release_commit", "file_count", "byte_count", "worktree_count",
            "review_attempt", "candidate_id", "workflow",
            "version", "release_tree", "candidate_commit", "review_commit", "evidence_id", "writeback_state")
    result = {**{key: record[key] for key in keys if key in record}, "state": record["phase"],
              "coordinator_strategy": configured_strategy(record), "usage":record.get("usage",dict(UNAVAILABLE))}
    if "version" in record:
        result.update(writeback=record["writeback_state"], cleanup_manifest_sha256=record["pending_sha256"])
    elif "review_attempt" in record:
        result["writeback"] = record["writeback_state"]
    return result


def archive_index(job, config):
    record = _record(job, config)
    if record is None:
        return None
    result = _summary(record)
    if "version" in record:
        result["writeback_target"] = {"kind":"copy", "path":config["writeback_copy"]["path"]}
    return result


def matches_request(job, title, files, config, subtasks=None, android_maintenance=None, workflow="feature", automatic=False):
    record = _record(job, config)
    return record is not None and record["request_sha256"] == request_fingerprint(
        title, files, config, subtasks, android_maintenance, workflow, automatic)


def _git(folder, *args, **options):
    # A local refs/replace entry may override a commit, tree, or blob without
    # changing its printed object ID. Read the actual released objects.
    return git(folder, "--no-replace-objects", *args, **options)


def _tag_commit(folder, name):
    ref = name if name.startswith("refs/tags/") else "refs/tags/" + name
    if _git(folder, "check-ref-format", ref, check=False).returncode:
        _reject("发布标签名称无效。")
    tag = _git(folder, "show-ref", "--verify", "--hash", ref, check=False)
    if tag.returncode:
        return None
    oid = tag.stdout.decode().strip()
    target = _git(folder, "rev-parse", "--verify", "--end-of-options", oid + "^{commit}", check=False)
    if target.returncode:
        _reject("发布标签没有指向提交。")
    return target.stdout.decode().strip()


def _commit(folder, release):
    if not isinstance(release, str) or not release or len(release) > 256 or release.startswith("-"):
        _reject("请指定已发布的 Git 提交号或标签。")
    matches = []
    if re.fullmatch("[0-9a-fA-F]{7,64}", release):
        matches = _git(folder, "rev-parse", "--disambiguate=" + release.lower()).stdout.decode().splitlines()
    exact = matches == [release.lower()]
    tag = None if exact else _tag_commit(folder, release)
    if tag and matches and matches != [tag]:
        _reject("此名称同时匹配标签与不同的 Git 对象。请指定完整 refs/tags/ 标签名或完整提交号。")
    if tag:
        commit = tag
    elif len(matches) == 1 and _git(folder, "cat-file", "-t", matches[0]).stdout.strip() == b"commit":
        commit = matches[0]
    else:
        _reject("找不到唯一的发布提交或标签。")
    if (_git(folder, "merge-base", "--is-ancestor", commit, "HEAD", check=False).returncode
            and not _git(folder, "for-each-ref", "--count=1", "--contains=" + commit, "--format=%(refname)",
                         "refs/heads", "refs/remotes", "refs/tags").stdout.strip()):
        _reject("发布提交已不在本地分支或标签可达的历史中。")
    return commit


def _verify_files(folder, commit, post):
    # ls-tree reports paths relative to folder even when this project is a
    # subdirectory of the release repository. Fetch only the delivered paths.
    rows = _git(folder, "ls-tree", "-z", "-l", commit, "--", *post).stdout.split(b"\0")
    verified = set()
    for row in filter(None, rows):
        header, raw = row.split(b"\t", 1)
        mode, kind, oid, size = header.split()
        path = raw.decode()
        if (path not in post or kind != b"blob" or mode not in {b"100644", b"100755"}
                or int(size) > 8_000_000):
            _reject("发布提交包含不支持的交付文件。")
        contents = _git(folder, "cat-file", "blob", oid.decode()).stdout
        if sha(contents) != post[path]:
            _reject("发布提交中的源码或测试与已验收版本不一致。")
        verified.add(path)
    if verified != set(post):
        _reject("发布提交缺少已验收的源码或测试。")


def _delivery(job, config, folder, commit):
    from lifecycle import check_request
    request = _json(job / "request.json")
    status = _json(job / "status.json")
    check_request(status, request)
    out = lifecycle.artifacts(job, status)
    if project_binding(request["config"]) != project_binding(config):
        _reject("作业所属工作区配置已改变。")
    if status.get("state") != "finished" or status.get("run_id") != job.name:
        _reject("只可归档已结束、通过验收且已写回的作业。")
    if "subtasks" in request:
        report = _json(out / "subtasks.json")
        if status.get("result") != report or report.get("workspace_id") != sha(str(folder).encode()):
            _reject("子任务报告与已完成的作业或工作区不符。")
        files = _batch_files(job, folder, commit, request["subtasks"], report)
        return request, report, files, {}
    report = _json(out / "report.json")
    if (status.get("result") != report or report.get("status") != "passed"
            or report.get("review_passed") is not True or report.get("evidence_passed") is not True
            or report.get("workspace_id") != sha(str(folder).encode())):
        _reject("公开交付、验收结果或工作区标识不符。")
    hashes = _approved_artifacts(out, report)
    review = _json(out / "review.json")
    evidence = _json(out / "evidence.json")
    if report.get("profile") not in {"android-maintenance", "polyflow-native-unittest"}:
        from delivery import validate_snapshot
        validate_snapshot(report, evidence, review, contract=_json(out/"contract.json"),
                          standards=_json(out/"standards.json"))
    if (not os.path.lexists(out / "applied.json")
            or report.get("patch_sha256") != hashes["change.patch"]
            or review.get("approved") is not True or review.get("standards_met") is not True
            or review.get("change_id") != report.get("change_id")
            or review.get("evidence_id") != report.get("evidence_id")):
        _reject("找不到与验收版本一致的写回记录。")
    identity = {}
    if "_review_repair" in status:
        identity = _repair_identity(job, status, request, report, evidence)
    elif "review_rework" in evidence:
        _reject("缺少 Android 返工来源。")
    paths = [safe_path(name) for name in report["changed_sources"] + report["changed_tests"]]
    post = report["postimages"]
    if not paths or len(set(paths)) != len(paths) or set(paths) != set(post) or "." in paths:
        _reject("交付的源码与测试文件清单不符。")
    _verify_files(folder, commit, post)
    relative = out.relative_to(job)
    files = _allowed(job, report, relative)
    for name in ("applied.json", "applying.json"):
        if name == "applying.json" and not os.path.lexists(out / name):
            continue
        receipt = _json(out / name)
        if not isinstance(receipt, dict) or receipt.get("patch_sha256") != hashes["change.patch"] or (
                identity and ("candidate_id" in receipt or "evidence_id" in receipt)
                and any(receipt.get(k) != identity[k] for k in ("candidate_id", "evidence_id"))):
            _reject("写回回执与当前验收版本不符。")
        files.add(relative / name)
    return request, report, files, identity


def _repair_identity(job, status, request, report, evidence):
    """The retained rejected round is provenance, never the release candidate."""
    from android_review_repair import INPUTS, attempt_dir, collect
    checkpoint = status["_review_repair"]
    attempt = lifecycle.review_attempt(status)
    source = checkpoint.get("source_attempt", 1)
    if (report.get("profile") != "android" or type(source) is not int or not 1 <= source < attempt
            or report.get("rework_attempt") != attempt - 1 or report.get("source_attempt", 1) != source
            or checkpoint.get("request_sha256") != sha(canonical(request))
            or checkpoint.get("base_commit") != report["base_commit"]
            or evidence.get("review_rework") != {k: checkpoint[k] for k in ("change_id","evidence_id","reason")}
            or any(report["artifact_sha256"][name] != checkpoint["files"][name] for name in INPUTS)):
        _reject("Android 返工来源、验收条件或轮次已改变。")
    collect(attempt_dir(job, source), checkpoint["files"])
    return {"review_attempt": attempt, "candidate_id": report["change_id"],
            "evidence_id": report["evidence_id"], "writeback_state": "applied"}


def _approved_artifacts(out, report):
    hashes = report.get("artifact_sha256", {})
    optional = OPTIONAL | ({"maintenance-files.json"} if report.get("profile") == "android-maintenance" else set())
    if not PUBLIC <= hashes.keys() <= PUBLIC | optional:
        _reject("验收产物清单不完整。")
    for name, digest in hashes.items():
        if sha(_data(out / name)) != digest:
            _reject("验收产物已改变：" + name)
    return hashes


def _batch_files(job, repo, release, titles, batch):
    out = Path("artifacts")
    files = {out / "subtasks.json"}
    steps = batch["steps"]
    tip = batch.get("final_commit", "")
    if (batch.get("status") != "subtasks_passed" or not COMMIT.fullmatch(tip)
            or not steps or [s["title"] for s in steps] != titles
            or _git(repo, "merge-base", "--is-ancestor", tip, release, check=False).returncode):
        _reject("发布提交还没有集成整条通过回归的子任务提交链。")
    parent = batch["base_commit"]
    postimages = {}
    for index, step in enumerate(steps, 1):
        relative = f"steps/{index:02d}"
        child = out / relative
        if step["artifact_dir"] != relative or sha(_data(job / child / "report.json")) != step["report_sha256"]:
            _reject("子任务报告路径或内容与交付记录不符。")
        report = _json(job / child / "report.json")
        oid = step["commit"]
        if (not COMMIT.fullmatch(oid) or step["parent_commit"] != parent or report.get("status") != "passed"
                or report.get("base_commit") != parent or report.get("commit") != oid
                or report.get("parent_commit") != parent or report.get("evidence_passed") is not True
                or report.get("review_passed") is not True
                or _git(repo, "rev-list", "--parents", "-n", "1", oid).stdout.decode().split() != [oid, parent]):
            _reject("子任务提交与已测试、评审的顺序不符。")
        hashes = _approved_artifacts(job / child, report)
        review = _json(job / child / "review.json")
        if (review.get("commit") != oid or review.get("approved") is not True or review.get("standards_met") is not True
                or review.get("evidence_id") != report["evidence_id"] or review.get("change_id") != report["change_id"]
                or hashes["change.patch"] != report["patch_sha256"]
                or set(report["postimages"]) != set(report["changed_sources"] + report["changed_tests"])):
            _reject("子任务评审意见与提交或测试版本不符。")
        files.update(_allowed(job, report, child))
        postimages.update(report["postimages"])
        parent = oid
    if parent != tip or not postimages:
        _reject("子任务末次提交与集成版本不符。")
    _verify_files(repo, release, postimages)
    summary_file = out / "regression/summary.json"
    summary = _json(job / summary_file)
    if (sha(_data(job / summary_file)) != batch["final_regression_sha256"] or summary != batch["final_regression"]
            or summary.get("status") != "passed" or summary.get("commit") != tip or not summary.get("runs")):
        _reject("整体回归记录与集成提交不符。")
    files.add(summary_file)
    for i, run in enumerate(summary["runs"], 1):
        dirname = f"gradle/{i:02d}" if summary["profile"] == "android" else "suite"
        if run["dir"] != dirname or run["status"] != "passed":
            _reject("整体回归结果与受管目录不符。")
        for name, digest in run["artifacts"].items():
            if Path(safe_path(name)).name != name or name == ".":
                _reject("整体回归产物名无效。")
            path = out / "regression" / dirname / name
            if sha(_data(job / path)) != digest:
                _reject("整体回归产物内容有变化。")
            files.add(path)
    return files


def _check_outputs(job, prefix, evidence, *, phases=PHASES):
    allowed = set()
    for phase in (*phases, "original") if "original" in evidence else phases:
        result = evidence[phase]
        phase_dir = prefix / phase
        allowed.add(phase_dir / "checks.json")
        if result.get("log") == "check.log":
            allowed.add(phase_dir / "check.log")
        case_file = result.get("case_artifact")
        if case_file:
            if Path(safe_path(case_file)).name != case_file:
                _reject("测试适配器声明的产物路径无效。")
            case = phase_dir / case_file
            if sha(_data(job / case)) != result.get("case_artifact_sha256"):
                _reject("用例产物与测试适配器所登记的内容不符。")
            allowed.add(case)
    return allowed


def _android_files(job, out, report, evidence):
    """Rebuild runner paths from phase and task order, never from arbitrary input."""
    android = out / "android"
    files = {android / name for name in ANDROID}
    if (sha(_data(job / android / "change.patch")) != report["patch_sha256"]
            or _json(job / android / "gradle-evidence.json") != evidence):
        _reject("Android 交付与已验收补丁或证据不同。")
    if model := evidence.get("model_discovery"):
        if sha(_data(job / android / "gradle-model.json")) != model["sha256"]:
            _reject("Gradle 模型与验收证据不符。")
        files.add(android / "gradle-model.json")

    def register(relative, result):
        if relative != result["artifact_dir"]:
            _reject("Gradle 归档目录与验收证据不符。")
        phase_dir = android / relative
        if _json(job / phase_dir / "gradle.json") != result:
            _reject("Gradle 回执与验收证据不符。")
        files.add(phase_dir / "gradle.json")
        if result.get("log") == "gradle.log":
            files.add(phase_dir / "gradle.log")
        for name, digest in result["xml_sha256"].items():
            if not re.fullmatch(r"junit-[1-9]\d*\.xml", name):
                _reject("Gradle XML 产物名称无效。")
            case = phase_dir / name
            if sha(_data(job / case)) != digest:
                _reject("Gradle XML 已偏离验收版本。")
            files.add(case)

    for index, probe in enumerate(evidence.get("baseline_probe", ()), 1):
        register(f"model-baseline/{index:02d}", probe)
    for index, task in enumerate(evidence["tasks"], 1):
        if "review_rework" in evidence:
            if len(evidence["tasks"]) != 1 or not all(task.get(p) for p in ("baseline", "rejected", "candidate")):
                _reject("Android 返工的复现或候选记录不完整。")
            register("reproduction/baseline", task["baseline"])
            register("reproduction/rejected", task["rejected"])
        elif task.get("baseline"):
            register(f"gradle/{index:02d}/baseline", task["baseline"])
        register(f"gradle/{index:02d}/candidate", task["candidate"])
    return files


def _allowed(job, report, out):
    files = {out / name for name in set(report["artifact_sha256"]) | {"report.json"}}
    evidence = _json(job / out / "evidence.json")
    if report.get("profile") == "android-maintenance":
        from android_maintenance import PROFILE, validate_delivery
        manifest = validate_delivery(job / out, report)
        files.update(out / PROFILE / name for name in manifest)
        progress = out / PROFILE / "progress.json"
        if _json(job/progress) != report:
            _reject("Android 维护最终进度与已完成交付不符。")
        files.add(progress)
    elif report.get("profile") == "android":
        files.update(_android_files(job, out, report, evidence))
    else:
        files.update(_check_outputs(job, out, evidence))
        if report.get("prior_attempt"):
            first = out / "attempts" / "01"
            files.update(first / name for name in ("developer.patch", "tester.patch", "change.patch",
                                                   "evidence.json", "review.json", "decision.json"))
            if "review_context_sha256" in report["prior_attempt"]:
                audit = first / "review-context.json"
                if sha(_data(job / audit)) != report["prior_attempt"]["review_context_sha256"]:
                    _reject("第一次评审的源码补读记录已改变。")
                files.add(audit)
            files.update(_check_outputs(job, first, _json(job / first / "evidence.json")))
    return files


def _identity(info, device, name):
    if info.st_dev == device:
        if stat.S_ISDIR(info.st_mode):
            return ["dir", info.st_dev, info.st_ino]
        if stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
            return ["file", info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]
    _reject("归档范围含有链接、挂载点或特殊文件：" + name)


def _inventory(job, allows, directories=None, *, retained=None):
    resuming = directories is not None
    if directories is None:
        directories = {parent for name in allows for parent in name.parents}
    # Repaired jobs span multiple rounds. Keep older and unregistered resources
    # outside this release's manifest, including their enclosing directories.
    traversal = directories | {p for f in allows | directories for p in f.parents}
    device = job.stat().st_dev
    found = {}

    def scan(relative):
        for path in (job / relative).iterdir():
            name = relative / path.name
            if name == Path(STAGE) or (name == Path(INDEX) and resuming):
                continue
            entry = _identity(path.lstat(), device, str(name))
            if entry[0] == "dir" and name in traversal:
                count = len(retained) if retained is not None else 0
                scan(name)
                if name in directories and (retained is None or len(retained) == count):
                    found[str(name)] = entry
            elif entry[0] == "file" and name in allows:
                found[str(name)] = entry
            elif retained is not None and name not in allows and name not in traversal and path.name != ".git":
                retained.append(str(name))
            else:
                _reject("任务目录中存在未登记的资源，已停止归档：" + str(name))
    scan(Path("."))
    return found


def _check_stage(job, payload):
    path = job / STAGE
    if os.path.lexists(path) and (_regular(path).st_size > len(payload) or not payload.startswith(_data(path))):
        _reject("检测到无法识别的归档暂存文件。")


def _store(job, record):
    payload = canonical(record) + b"\n"
    _check_stage(job, payload)
    staging = job / STAGE
    flags = os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK
    if not staging.exists():
        flags |= os.O_CREAT | os.O_EXCL
    with _parent_fd(staging) as parent:
        fd = os.open(STAGE, flags, 0o600, dir_fd=parent)
        with os.fdopen(fd, "r+b") as stream:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > len(payload)
                    or not payload.startswith(stream.read())):
                _reject("无法确认归档暂存文件的归属。")
            stream.seek(0)
            stream.write(payload)
            stream.flush()
            os.fsync(fd)
        os.replace(STAGE, INDEX, src_dir_fd=parent, dst_dir_fd=parent)
        os.fsync(parent)


def _remove_entry(path, entry):
    with _parent_fd(path) as parent:
        info = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
        if _identity(info, entry[1], path.name) != entry:
            _reject("资源在归档期间改变，已停止清理：" + path.name)
        if entry[0] == "dir":
            os.rmdir(path.name, dir_fd=parent)
        else:
            os.unlink(path.name, dir_fd=parent)


def _finish(job, config, record, confirmed):
    manifest = record["pending"]
    if not isinstance(manifest, dict) or sha(canonical(manifest)) != record["pending_sha256"]:
        _reject("归档中的资源清单已损坏。")
    for name in manifest:
        if name == "." or safe_path(name) != name:
            _reject("归档清单包含无效路径。")
    files = {Path(name) for name, entry in manifest.items() if entry[0] == "file"}
    directories = {Path(name) for name, entry in manifest.items() if entry[0] == "dir"}
    retained = [] if "review_attempt" in record else None
    remaining = _inventory(job, files, directories, retained=retained)
    if any(manifest.get(name) != entry for name, entry in remaining.items()):
        _reject("待清理材料在归档中断后发生变化。")
    response = _summary(record)
    if not confirmed:
        response["files"] = sorted(name for name, entry in remaining.items() if entry[0] == "file")
        if retained is not None:
            response["retained"] = sorted(retained)
    outcomes = {}
    if "worktrees_sha256" in record:
        ledger = job / managed_worktrees.LEDGER
        if not os.path.lexists(ledger) or sha(_data(ledger)) != record["worktrees_sha256"]:
            _reject("工作树登记表已丢失或更改，请保留作业材料。")
        # Keep the ledger and every delivery file until all owned trees have
        # been handled. Crash recovery can repeat an already successful Git
        # removal: the resource owner then reports that registration as absent.
        cleared = {key: value for key, value in record.items() if key != "worktrees_sha256"}
        _check_stage(job, canonical(cleared) + b"\n")
        operation = managed_worktrees.cleanup if confirmed else managed_worktrees.preview
        rows = operation(job, config, record["release_commit"])
        if len(rows) != record["worktree_count"]:
            _reject("归档中的工作树数量与登记表不一致。")
        outcomes["worktrees"] = rows
        if any(row["action"] == "keep" for row in rows):
            return {**response, **outcomes, "file_cleanup_deferred": True}
        if not confirmed:
            return {**response, **outcomes}
        if any(row["action"] not in {"removed", "absent"} for row in rows):
            _reject("工作树清理未返回明确结果，已保留作业材料。")
        # Persist this boundary before deleting the ledger itself.
        _store(job, cleared)
        record = cleared
    final = {key: value for key, value in record.items() if key not in {"pending", "pending_sha256"}}
    final["phase"] = "archived"
    _check_stage(job, canonical(final) + b"\n")
    if not confirmed:
        return response
    for name in sorted(remaining, key=lambda value: (-len(Path(value).parts), value)):
        _remove_entry(job / name, remaining[name])
    if _inventory(job, files, directories, retained=retained):
        _reject("清理期间出现新的资源，已停止归档。")
    _store(job, final)
    return {**_summary(final), **outcomes}


def archive(job, config, release, confirmed=False):
    """Caller holds job_lock(job); preview is read-only even for interrupted jobs."""
    if type(confirmed) is not bool:
        _reject("confirmed 需要布尔值。")
    if confirmed and (not isinstance(release, str) or not COMMIT.fullmatch(release)):
        _reject("确认归档须使用预览所列的完整发布提交号。")
    folder = Path(config["workspace"]).expanduser().resolve(strict=True)
    record = _record(job, config)
    for key in ("workspace", "input_root", "private_root", "standards", "policy_file"):
        if key in config:
            protected = Path(config[key]).resolve()
            if job.is_relative_to(protected) or protected.is_relative_to(job):
                _reject("作业与登记的源码、资料或规则路径重叠。")
    if record and record["phase"] == "archived" and release == record["release_commit"]:
        return _summary(record)
    commit = _commit(folder, release)
    if confirmed and commit != release:
        _reject("确认归档须使用预览所列的完整发布提交号。")
    if record:
        if commit != record["release_commit"]:
            _reject("该任务已绑定另一发布提交。")
        if record["phase"] == "archived":
            return _summary(record)
        return _finish(job, config, record, confirmed)
    active = job / "active.lock"
    _regular(active)
    with os.fdopen(os.open(active, os.O_RDONLY | os.O_NOFOLLOW), "rb") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            _reject("后台任务仍在运行。")
        request, report, allowed, identity = _delivery(job, config, folder, commit)
        from coordinator_resume import history_files
        allowed.update(history_files(job, _json(job/"status.json")))
        allowed.update(Path(name) for name in ("request.json","status.json","active.lock"))
        ledger = job / managed_worktrees.LEDGER
        resource_fields = {}
        preview = {}
        if os.path.lexists(ledger):
            allowed.add(Path(managed_worktrees.LEDGER))
            digest = sha(_data(ledger))
            rows = managed_worktrees.preview(job, config, commit)
            resource_fields = {"worktree_count": len(rows), "worktrees_sha256": digest}
            preview["worktrees"] = rows
            if any(row["action"] == "keep" for row in rows):
                preview["file_cleanup_deferred"] = True
        retained = [] if identity else None
        manifest = _inventory(job, allowed, retained=retained)
        if retained is not None:
            preview["retained"] = sorted(retained)
        files = sorted(name for name, entry in manifest.items() if entry[0] == "file")
        record = {"run_id": job.name, "phase": "archiving", "release_commit": commit,
                  "workspace_id": report["workspace_id"], "binding_sha256": sha(canonical(project_binding(config))),
                  "request_sha256": request_fingerprint(request["title"], request["files"], config, request.get("subtasks"),
                                                       request.get("android_maintenance"), request.get("workflow","feature"),
                                                       request.get("automatic",False)),
                  "file_count": len(files), "byte_count": sum(manifest[name][3] for name in files),
                  "pending": manifest, "pending_sha256": sha(canonical(manifest)), **resource_fields, **identity}
        if "subtasks" not in request and "android_maintenance" not in request:
            record["workflow"] = request.get("workflow","feature")
        if "coordinator_strategy" in request["config"]:
            record["coordinator_strategy"] = configured_strategy(request["config"])
        from job_usage import summary
        metered = summary(_json(job / "status.json"))
        if metered["availability"] in {"recorded", "partial"}:
            record["usage"] = metered
        _check_stage(job, canonical(record) + b"\n")
        if not confirmed:
            return {**_summary(record), "state": "archive_preview", "files": files, **preview}
        _store(job, record)
        return _finish(job, config, record, True)
