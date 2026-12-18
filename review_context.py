"""Supply reviewer-requested source only from the tested Git candidate."""
from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path, PurePosixPath
import re
import tempfile

from common import STR, WorkflowError, array, blobs, canonical, git, safe_path, save, sha, snapshot_digest
from project import RESERVED


MAX_FILES = 12
MAX_BYTES = 120_000
MAX_DIRECTORY_BYTES = 200_000
OBJECT_ID = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")


def _public_path(name):
    try:
        path = PurePosixPath(safe_path(name))
    except WorkflowError:
        return False
    return (not any(p.casefold() in RESERVED for p in path.parts)
            and path.suffix.casefold() not in {".pem", ".key", ".keystore", ".p12", ".jks", ".env"})


@contextmanager
def _candidate(repo, base, patch, docs, merge_parents=None, preceding_commit=None):
    if not isinstance(base, str) or not OBJECT_ID.fullmatch(base) or not isinstance(patch, bytes) or not patch:
        raise WorkflowError("评审候选的基线或补丁无效。")
    patch_sha = sha(patch)
    if "gradle_evidence" in docs:
        evidence = docs["gradle_evidence"]
        change = sha(canonical({"base_commit": base, "patch_sha256": patch_sha}))
    else:
        evidence = docs["test_evidence"]
        change = sha(canonical([base, patch_sha, docs["contract"], docs["standards"]]))
    eid = sha(canonical(evidence))
    if (docs["change_id"] != change or docs["evidence_id"] != eid
            or evidence.get("base_commit") != base or evidence.get("change_id") != change):
        raise WorkflowError("评审候选和测试证据的版本不一致。")
    with tempfile.TemporaryDirectory(prefix="polyflow-review-tree-") as tmp:
        # All newly created objects and the temporary index live here, even for a large business repo.
        store = Path(tmp)
        fmt = "sha1" if len(base) == 40 else "sha256"
        git(repo, "init", "--bare", "--template=", "--object-format=" + fmt, "-q", str(store))
        objects = git(repo, "rev-parse", "--path-format=absolute", "--git-path", "objects").stdout.rstrip(b"\n")
        if b"\n" in objects or b"\r" in objects or not Path(objects.decode()).is_dir():
            raise WorkflowError("无法绑定基线 Git 对象目录。")
        (store / "objects/info/alternates").write_bytes(objects + b"\n")
        git(store, "read-tree", base)
        git(store, "apply", "--cached", "--whitespace=nowarn", "-", data=patch)
        tree = git(store, "write-tree").stdout.decode().strip()
        binding = dict(base_commit=base, patch_sha256=patch_sha, tree=tree, change_id=change, evidence_id=eid)
        commit = docs.get("commit")
        if (evidence.get("tree", tree) != tree or evidence.get("patch_sha256", patch_sha) != patch_sha
                or evidence.get("candidate_commit", commit) != commit):
            raise WorkflowError("测试记录标注的树、提交或补丁与送审候选不同。")
        if "snapshot_paths" in evidence:
            tested = evidence["candidate"]["snapshot_sha256"]
            if snapshot_digest(blobs(store, tree, evidence["snapshot_paths"])) != tested:
                raise WorkflowError("候选源码快照与实际测试的摘要不一致。")
            binding["snapshot_sha256"] = tested
        diff = patch
        if commit is not None:
            parents = [preceding_commit or base] if merge_parents is None else list(merge_parents)
            if (not isinstance(commit, str) or not OBJECT_ID.fullmatch(commit) or docs.get("parent_commit") != base
                    or git(store, "rev-list", "--parents", "-n", "1", commit).stdout.decode().split() != [commit, *parents]
                    or git(store, "rev-parse", commit + "^{tree}").stdout.decode().strip() != tree):
                raise WorkflowError("评审候选与指定子任务提交不匹配。")
            binding["commit"] = commit
            if "task_graph" in evidence:
                _check_graph_history(store, base, commit, evidence)
                binding["plan_digest"] = evidence["task_graph"]["plan_digest"]
                binding["parents"] = parents
            elif merge_parents is not None:
                if (len(parents) != 2 or len(set(parents)) != 2 or evidence.get("merge_parents") != parents
                        or any(git(store, "rev-list", "--parents", "-n", "1", parent).stdout.decode().split() != [parent, base]
                               for parent in parents)):
                    raise WorkflowError("终审提交的两个父提交必须各自直接来自业务基线。")
                binding["merge_parents"] = parents
            elif preceding_commit is not None:
                if (evidence.get("preceding_commit") != preceding_commit
                        or git(store, "rev-list", "--parents", "-n", "1", preceding_commit).stdout.decode().split()
                        != [preceding_commit, base]):
                    raise WorkflowError("重排后的终审提交不在已验收的前序提交上。")
                binding["preceding_commit"] = preceding_commit
            diff = git(store, "diff", "--no-color", "--no-ext-diff", "--no-textconv", "--full-index", "--binary",
                       "--no-renames", "--src-prefix=a/", "--dst-prefix=b/", base, commit, "--").stdout
        if docs["diff"] != diff.decode():
            raise WorkflowError("送审差异与指定候选不匹配。")
        yield store, binding


def _check_graph_history(store, base, commit, evidence):
    """Every reviewed ancestor after base must be a tested node or a recorded join."""
    graph = evidence["task_graph"]
    nodes = graph["nodes"]
    supplied = {row["id"]:row["commit"] for row in nodes}
    expected = {row["id"]:row["commit"] for row in evidence["branches"]}
    history = {row["commit"]:[row["parent"]] for row in nodes}
    history.update({row["commit"]:row["parents"] for row in graph["merges"]})
    if (not nodes or len(supplied) != len(nodes) or expected != supplied or
            len(history) != len(nodes) + len(graph["merges"]) or
            any(len(set(row["parents"])) != 2 for row in graph["merges"])):
        raise WorkflowError("任务图提交与分支测试记录不一致。")
    lines = git(store,"rev-list","--parents",commit,"^"+base).stdout.decode().splitlines()
    actual = {line.split()[0]:line.split()[1:] for line in lines}
    if (history != actual or any(parent != base and parent not in actual
                                 for parents in actual.values() for parent in parents)):
        raise WorkflowError("最终提交历史与受测任务图不一致。")


def _directory(store, tree, paths):
    # Only host-authorized production paths in the tested snapshot are eligible; never follow symlinks.
    allowed = sorted({p for p in paths if _public_path(p)})
    entries = {}
    for start in range(0, len(allowed), 128):
        batch = allowed[start:start + 128]
        for record in git(store, "ls-tree", "-l", "-z", tree, "--", *batch).stdout.split(b"\0"):
            if not record:
                continue
            header, raw = record.split(b"\t", 1)
            name = raw.decode("utf-8")
            mode, kind, oid, size = header.split()
            if name in batch and mode in (b"100644", b"100755") and kind == b"blob" and int(size) <= MAX_BYTES:
                entries[name] = (oid.decode(), int(size))
    return entries


def _requested_sources(store, entries, paths):
    if (not isinstance(paths, list) or len(paths) > MAX_FILES
            or any(not isinstance(p, str) or p not in entries for p in paths) or len(paths) != len(set(paths))):
        raise WorkflowError("评审补读须从获准生产源码中选取至多 12 个不重复的文件。")
    if sum(entries[p][1] for p in paths) > MAX_BYTES:
        raise WorkflowError("评审补读超过本轮源码字节上限。")
    sources, deliveries = {}, {}
    for path in paths:
        oid, size = entries[path]
        raw = git(store, "cat-file", "blob", oid).stdout
        try:
            if b"\0" in raw or len(raw) != size:
                raise ValueError()
            sources[path] = raw.decode("utf-8")
        except ValueError:
            raise WorkflowError("评审补读仅支持候选中的普通 UTF-8 生产源码。") from None
        deliveries[path] = {"bytes": size, "sha256": sha(raw)}
    return sources, deliveries


def review_with_sources(rooms, docs, schema, *, repo, base, patch, production_paths, audit_path,
                        merge_parents=None, preceding_commit=None):
    """Return the ordinary final verdict. Only the first reviewer turn may request more files."""
    with _candidate(repo, base, patch, docs, merge_parents, preceding_commit) as (store, binding):
        entries = _directory(store, binding["tree"], production_paths)
        # Keep a regular diff-only review possible even when a repository has unusually long path names.
        available, directory_bytes = [], 2
        for name in sorted(entries):
            directory_bytes += len(canonical(name)) + 1
            if directory_bytes > MAX_DIRECTORY_BYTES:
                break
            available.append(name)
        selection = {"binding": binding, "available_files": available, "total_eligible_files": len(entries),
                     "directory_truncated": len(available) < len(entries)}
        # The audit is public to the job owner, so protect file names before saving the first receipt.
        rooms.check(selection)
        entries = {name: entries[name] for name in available}
        first = deepcopy(schema)
        first["properties"]["read_more"] = array(STR)
        first["required"].append("read_more")
        guidance = ("如需确认调用方、已有规则或重复实现，先在 read_more 中申请所需生产文件的精确相对路径，最多 12 个、"
                    "合计 120000 个 UTF-8 字节。申请时 approved、standards_met 填 false，checks 和 test_brief 留空。"
                    "如 schema 包含 maintenance_cost，申请时可填不适用、说明尚待补读，并将三个依据数组留空。"
                    "资料充足时 read_more 填空数组，并直接给出正常终审。文件清单仅含路径；directory_truncated 为 true 时，"
                    "当前清单仅为候选的一部分，申请范围以实际列出的路径为准。")
        audit = {**selection, "requests": [],
                 "deliveries": {}, "calls": [], "status": "offered"}
        save(audit_path, audit)

        def call(kind, payload, output_schema):
            turn = {"kind": kind, "input_sha256": sha(canonical(payload))}
            audit["calls"].append(turn)
            save(audit_path, audit)
            answer = rooms.call("reviewer", payload, output_schema)
            receipt = rooms.calls[-1]["receipt"]
            if merge_parents is not None or preceding_commit is not None:
                thread = receipt.get("thread_id")
                receipt = {k: receipt[k] for k in ("backend", "model", "usage", "turn_started_at", "turn_ended_at") if k in receipt}
                if thread:
                    receipt["thread_sha256"] = sha(thread.encode())
            turn.update(receipt=receipt, response_sha256=sha(canonical(answer)))
            for key in ("change_id", "evidence_id", "commit"):
                if key in binding and answer.get(key) != binding[key]:
                    raise WorkflowError("评审请求或回执与候选版本不一致。")
            return answer

        try:
            initial = {**docs, "source_selection": {**selection, "instruction": guidance}}
            answer = call("offer", initial, first)
            requested = answer.get("read_more", [])
            rooms.check(requested)
            audit["request_sha256"] = sha(canonical(requested))
            sources, deliveries = _requested_sources(store, entries, requested)
            if requested:
                if answer.get("approved") is not False:
                    raise WorkflowError("评审补读请求须在放行候选之前提交。")
                audit.update(requests=requested, status="requested")
                save(audit_path, audit)
                payload = {**docs, "source_selection": {"binding": binding, "requested": requested},
                           "review_sources": sources}
                # Check the whole payload before recording hashes of delivered source.
                rooms.check(payload)
                audit.update(deliveries=deliveries, status="delivered")
                save(audit_path, audit)
                review = call("review", payload, schema)
            else:
                review = {k: v for k, v in answer.items() if k != "read_more"}
            audit.update(status="completed", review_sha256=sha(canonical(review)))
        except WorkflowError:
            audit["status"] = "denied"
            save(audit_path, audit)
            raise
        except Exception:
            audit["status"] = "failed"
            save(audit_path, audit)
            raise
        save(audit_path, audit)
        return review
