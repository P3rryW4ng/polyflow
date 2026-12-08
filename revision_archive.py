"""Release and archive a versioned Python delivery written to an independent copy."""
from contextlib import ExitStack
import fcntl
import os
from pathlib import Path

from archive_job import (COMMIT, INDEX, OPTIONAL, PUBLIC, SHA256, STAGE, _check_outputs, _check_stage, _commit,
                         _data, _git, _identity, _json, _record, _regular, _reject, _remove_entry, _store, _summary, _tag_commit,
                         job_lock, request_fingerprint)
from apply_change import _native_tree, _verified_patch
from common import canonical, project_binding, safe_path, sha
from coordinator_strategy import configured_strategy
import managed_worktrees
from writeback_target import resolve_target

ROOTS = ("job", "writeback")
VERSION_FILES = PUBLIC | OPTIONAL | {"increment.patch", "stale-rejection.json", "test-plan.json", "v1-to-v2.patch"}


def _files_for_version(job, prefix, report):
    """Use the approved manifest and test-runner declarations to identify owned files."""
    evidence = _json(job / prefix / "evidence.json")
    review = _json(job / prefix / "review.json")
    if (report["profile"] != "polyflow-native-unittest" or report["status"] != "passed"
            or not evidence.get("gate") or not review.get("approved") or not review.get("standards_met")
            or not evidence["candidate_commit"] == report["candidate_commit"] == review["commit"]
            or not sha(canonical(evidence)) == report["evidence_id"] == review["evidence_id"]):
        _reject("版本历史与已验收记录不一致：" + str(prefix))
    files = {prefix / "report.json"}
    for name, digest in report["artifact_sha256"].items():
        if name not in VERSION_FILES:
            continue
        relative = prefix / name
        if sha(_data(job / relative)) != digest:
            _reject("版本工单的验收材料已改变：" + str(relative))
        files.add(relative)
    files.update(_check_outputs(job, prefix, evidence, phases=tuple(
        phase for phase in ("baseline", "targeted", "candidate") if phase in evidence)))
    return files


def _job_files(job, versions):
    paths = {Path(name) for name in ("request.json", "status.json", "active.lock")}
    v1 = Path("artifacts")
    paths.update(_files_for_version(job, v1, _json(job / v1 / "report.json")))
    for version in versions:
        folder = Path(f"revision-v{version}")
        out = folder / "artifacts"
        paths.update(folder / name for name in ("request.json", "status.json", "active.lock"))
        paths.update(_files_for_version(job, out, _json(job / out / "report.json")))
        if version == 2:
            pointer = folder / "version-pointer.json"
            snapshot = folder / "v1-status-snapshot.json"
            if (os.path.lexists(job / pointer) and os.path.lexists(job / snapshot)
                    and _json(job / pointer).get("v1_snapshot_sha256") == sha(_data(job / snapshot))):
                paths.update((pointer, snapshot))
    return paths


def _scan(root, allowed, *, index_root=False):
    """List only declared regular files; do not descend into undeclared resources."""
    directories = {parent for name in allowed for parent in name.parents}
    found, kept = {}, []
    device = root.stat().st_dev

    def scan(relative):
        for path in sorted((root / relative).iterdir()):
            name = relative / path.name
            if index_root and name in {Path(INDEX), Path(STAGE)}:
                continue
            if name in directories:
                if _identity(path.lstat(), device, str(name))[0] != "dir":
                    _reject("登记的归档材料目录已改变：" + str(name))
                scan(name)
            elif name in allowed:
                entry = _identity(path.lstat(), device, str(name))
                if entry[0] != "file":
                    _reject("登记的归档文件已改变：" + str(name))
                found[str(name)] = [*entry, sha(_data(path))]
            else:
                kept.append({"path": str(name), "reason": "未列入版本验收或副本写回清单，保留。"})
    scan(Path("."))
    return found, kept


def _worktrees(job, config, target):
    """A copy release does not transfer ownership of any Git worktree."""
    registered = managed_worktrees._load(job)["entries"]
    owned = {str(job.parent.parent / "worktrees" / job.name / key) for key in registered}
    rows = {}
    for repository, owner in ((target, "写回副本"), (Path(config["workspace"]), "原现场")):
        for field in _git(repository, "worktree", "list", "--porcelain", "-z").stdout.split(b"\0"):
            if not field.startswith(b"worktree "):
                continue
            path = os.fsdecode(field.removeprefix(b"worktree "))
            folder = Path(path)
            clean = None
            if folder.is_dir() and not folder.is_symlink():
                try:
                    managed_worktrees._no_external_filters(folder)
                    probe = _git(folder, "status", "--porcelain=v1", "--untracked-files=all", check=False)
                    if not probe.returncode:
                        clean = not probe.stdout
                except (OSError, ValueError):
                    pass
            scope = ("本工单登记" if path in owned else owner + ("根工作区" if folder == repository else "未登记工作树"))
            rows[path] = {"path": path, "owner":scope, "clean":clean, "action":"keep",
                          "reason":"副本发布归档只清理副本状态目录内的工单文件。"}
    for path in owned - rows.keys():
        rows[path] = {"path":path, "owner":"本工单登记", "clean":None, "action":"keep",
                      "reason":"Git 未列出此登记路径，保留以便核对。"}
    return list(rows.values())


def _preview(record, roots, scans, worktrees):
    response = _summary(record)
    response.update(state="archive_preview", cleanup_roots=[], worktrees=worktrees,
                    writeback={"state":"applied", "receipts":[]})
    for label, path in roots.items():
        files, kept = scans[label]
        response["cleanup_roots"].append({"root":str(path), "files":sorted(files), "file_count":len(files),
                                           "byte_count":sum(entry[3] for entry in files.values()), "retained":kept})
    response["writeback"]["receipts"] = [
        {"path":str(roots["writeback"] / name), "bytes":entry[3], "sha256":entry[-1]}
        for name, entry in sorted(scans["writeback"][0].items())]
    index = {"path":str(roots["job"] / INDEX),
             "fields": sorted({*_summary(record), "state"})}
    response["archive_index"] = index
    return response


def _deletion_details(roots, manifest):
    """Report the removed files against the same directory used for cleanup."""
    details = {}
    for label, key in (("job", "job"), ("writebacks", "writeback")):
        root = roots[key]
        entries = manifest[key]
        paths = [root / name for name in entries]
        details[label] = {
            "root": str(root),
            "relative_paths": sorted(path.relative_to(root).as_posix() for path in paths),
            "file_count": len(paths),
            "byte_count": sum(entry[3] for entry in entries.values()),
        }
    return details


def _finish(job, record, roots, scans):
    for label in ROOTS:
        for name, entry in scans[label][0].items():
            _remove_entry(roots[label] / name, entry[:-1])
    for label in ROOTS:
        allowed = {Path(name) for name in record["pending"][label]}
        if _scan(roots[label], allowed, index_root=(label=="job"))[0]:
            _reject("清理期间出现新的登记文件，已停止归档。")
    final = {key: value for key, value in record.items() if key not in {"pending", "root_identity"}}
    final["phase"] = "archived"
    _store(job, final)
    return _summary(final)


def _check_receipts(receipts, report):
    expected = {key: report[key] for key in ("candidate_commit", "evidence_id", "patch_sha256")}
    files = {Path("applied.json")}
    if not os.path.lexists(receipts / "applied.json"):
        _reject("目标副本缺少已完成的版本写回回执。")
    if os.path.lexists(receipts / "applying.json"):
        files.add(Path("applying.json"))
    if any(_json(receipts / name) != expected for name in files):
        _reject("目标副本的写回回执与当前已验收版本不一致。")
    return files


def _check_approval(approved, actual):
    if approved != actual:
        _reject(f"待清理清单摘要与用户批准的摘要不一致，请重新预览。当前摘要：{actual}")


def archive_copy(job, config, release, confirmed, *, versions=(), current=None, cleanup_manifest_sha256=None,
                 release_tag=None):
    """Caller owns the job lock. Previews never create an index or clean up resources."""
    if type(confirmed) is not bool:
        _reject("confirmed 需要布尔值。")
    if confirmed and (not isinstance(release, str) or not COMMIT.fullmatch(release)):
        _reject("确认归档须使用预览所列的完整发布提交号。")
    if (confirmed or cleanup_manifest_sha256 is not None) and (
            not isinstance(cleanup_manifest_sha256, str) or not SHA256.fullmatch(cleanup_manifest_sha256)):
        _reject("确认副本版本单归档须提供用户批准的 cleanup_manifest_sha256。")
    if release_tag is not None and (not isinstance(release_tag, str) or not release_tag or len(release_tag) > 256):
        _reject("发布标签名称无效。")
    record = _record(job, config)
    version = record["version"] if record else versions[-1]
    state = job.parent.parent
    target, receipts, kind = resolve_target(state, config, job, version)
    if kind != "copy" or not receipts.is_relative_to(state / "writebacks" / job.name):
        _reject("此归档入口只支持已登记的独立写回副本。")
    roots = {"job":job, "writeback":receipts}
    with job_lock(target / ".git"), ExitStack() as locks:
        commit = _commit(target, release)
        if confirmed and commit != release:
            _reject("确认归档须使用预览所列的完整发布提交号。")
        if release_tag is not None and _tag_commit(target, release_tag) != commit:
            _reject("副本发布标签已变化或未指向确认的发布提交。")
        tree = _git(target, "rev-parse", commit + "^{tree}").stdout.decode().strip()
        if record:
            if commit != record["release_commit"] or tree != record["release_tree"]:
                _reject("该版本工单已绑定另一发布提交或验收树。")
            if cleanup_manifest_sha256 is not None:
                _check_approval(cleanup_manifest_sha256, record["pending_sha256"])
            if record["phase"] == "archived":
                return _summary(record)
            if record.get("root_identity") != {
                    label: _identity(path.lstat(), path.stat().st_dev, str(path)) for label,path in roots.items()}:
                _reject("归档目录在预备清理后已改变。")
            manifest = record["pending"]
            if set(manifest) != set(ROOTS) or sha(canonical(manifest)) != record["pending_sha256"]:
                _reject("归档中的资源清单已损坏。")
            scans = {label: _scan(roots[label], {Path(safe_path(name)) for name in manifest[label]}, index_root=(label=="job"))
                     for label in ROOTS}
            if any(manifest[label].get(name) != entry for label in ROOTS for name, entry in scans[label][0].items()):
                _reject("待清理材料在归档中断后发生变化。")
            rows = _worktrees(job, config, target)
        else:
            for folder in [job, *(job / f"revision-v{number}" for number in versions)]:
                active = folder / "active.lock"
                _regular(active)
                handle = locks.enter_context(os.fdopen(os.open(active, os.O_RDONLY | os.O_NOFOLLOW), "rb"))
                try:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    _reject("后台任务仍在运行。")
            status = current(job, config)
            report = status.get("result", {})
            if (status["state"] != "finished" or status.get("version") != version
                    or report.get("status") != "passed" or report.get("profile") != "polyflow-native-unittest"):
                _reject("只有通过验收的当前 Python 版本可以归档。")
            out = job / f"revision-v{version}" / "artifacts"
            patch, evidence = _verified_patch(config, out, report)
            writeback_files = _check_receipts(receipts, report)
            if tree != evidence["candidate"].get("tested_tree"):
                _reject("发布提交的 Git 树与当前已验收候选树不一致。")
            _native_tree(target, report, evidence, patch)
            scans = {"job":_scan(job, _job_files(job, versions), index_root=True),
                     "writeback":_scan(receipts, writeback_files)}
            manifest = {label: scans[label][0] for label in ROOTS}
            if "applied.json" not in manifest["writeback"]:
                _reject("扫描期间副本写回回执已丢失。")
            request = _json(job / "request.json")
            rows = _worktrees(job, config, target)
            record = {"run_id":job.name, "phase":"archiving", "version":version, "release_commit":commit, "release_tree":tree,
                      "candidate_commit":report["candidate_commit"], "evidence_id":report["evidence_id"],
                      "review_commit":status["verification"]["review"]["commit"], "writeback_state":"applied",
                      "copy_binding_sha256":sha(canonical(config["writeback_copy"])), "workspace_id":report["workspace_id"],
                      "binding_sha256":sha(canonical(project_binding(config))), "usage":status["usage"],
                      "coordinator_strategy":configured_strategy(request["config"]),
                      "request_sha256":request_fingerprint(request["title"], request["files"], config),
                      "file_count":sum(len(files) for files in manifest.values()),
                      "byte_count":sum(entry[3] for files in manifest.values() for entry in files.values()),
                      "worktree_count":len(rows), "pending":manifest, "pending_sha256":sha(canonical(manifest)),
                      "root_identity":{label:_identity(path.lstat(), path.stat().st_dev, str(path))
                                       for label,path in roots.items()}}
            if cleanup_manifest_sha256 is not None:
                _check_approval(cleanup_manifest_sha256, record["pending_sha256"])
            _check_stage(job, canonical(record) + b"\n")
            if confirmed:
                _store(job, record)
        if not confirmed:
            view = _preview(record, roots, scans, rows)
            view["writeback_target"] = {"kind":kind, "path":str(target)}
            return view
        result = _finish(job, record, roots, scans)
        result["deleted"] = _deletion_details(roots, record["pending"])
        return result
