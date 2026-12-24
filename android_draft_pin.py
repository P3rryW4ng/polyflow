"""Bind the exact Android production diff to its discovery attempt and baseline."""
import json
import re
from pathlib import Path
from subprocess import TimeoutExpired
from tempfile import TemporaryDirectory

from adapters.android.android_engine import MAX_PATCH, allowed_edit, valid_path
from android_discovery_checkpoint import load_frozen
from android_scope import MAX_PROOFS, MAX_SOURCES, SOURCE_BUDGET, _plan, require
from archive_job import _data
from common import WorkflowError, blobs, canonical, git, materialize, safe_path, sha
from lifecycle import artifacts, request_digest
from policy import enforce


def _roots(project):
    """Intersect the frozen model with supported source sets, never infer roots from a patch."""
    folder = project["directory"]
    def declared(kind, suffixes):
        return [p for p in project["sources"].get(kind, ())
                if p in {f"{folder}/src/{kind}/{suffix}" for suffix in suffixes}]
    production = declared("main", ("java","kotlin","res")) + declared("debug", ("java","kotlin","res"))
    tests = declared("test", ("java","kotlin")) + declared("testDebug", ("java","kotlin"))
    return production, tests


def source_delta(originals, changes):
    return [
        dict(path=path, operation="modify" if path in originals else "add",
             before_sha256=sha(originals[path][0]) if path in originals else None,
             after_sha256=sha(changes[path][0]))
        for path in sorted(changes)
    ]


def _extract(repo, base, paths, patch, read_paths):
    """Replay against tracked regular files in a disposable index and compare the full diff."""
    require(0 < len(patch) <= MAX_PATCH, "开发草稿为空或超过补丁上限。")
    records = git(repo, "ls-tree", "-r", "-z", base).stdout.split(b"\0")
    tree = {}
    for record in filter(None, records):
        entry, name = record.split(b"\t", 1)
        tree.setdefault(name.decode().casefold(), []).append((name.decode(), entry.split()[0]))
    originals = {}
    for path in paths:
        key = path.casefold()
        existing = tree.get(key)
        if existing:
            require(existing == [(path, b"100644")] and path in read_paths,
                    "修改文件须与已读取的同名普通 Git 基线文件一致：" + path)
            originals.update(blobs(repo, base, [path]))
        else:
            require(not any(key.startswith(name+"/") or name.startswith(key+"/") for name in tree),
                    "新增文件会覆盖基线中的文件、链接或目录：" + path)
    with TemporaryDirectory(prefix="polyflow-draft-index-") as tmp:
        root = Path(tmp).resolve()
        git(root, "init", "--template=", "-q")
        if originals:
            materialize(root, originals)
            git(root, "add", "-f", "--", ".")
        before = git(root, "write-tree").stdout.decode().strip()
        require(git(root, "apply", "--cached", "--whitespace=nowarn", "-", data=patch, check=False).returncode == 0,
                "草稿补丁无法应用到已登记的原始 Git 基线。")
        entries = git(root, "ls-files", "--stage", "-z").stdout.split(b"\0")
        require({entry.split(b"\t",1)[-1].decode() for entry in entries if entry} == set(paths)
                and all(entry.startswith(b"100644 ") for entry in entries if entry),
                "草稿含未声明的文件、删除、可执行文件或链接。")
        diff = git(root, "diff", "--cached", "--no-ext-diff", "--no-textconv", "--no-renames",
                   "--full-index", "--binary", before).stdout
        require(diff == patch, "草稿补丁与基线重建的完整差异不一致。")
        changed = {path:(git(root, "show", ":"+path).stdout, False) for path in paths}
    require(sum(len(body) for body,_ in changed.values()) <= SOURCE_BUDGET and
            all(body.strip() and b"\0" not in body for body,_ in changed.values()), "草稿源码为空、非文本或超出投递上限。")
    return originals, changed


def _check_plan(repo, base, records, frozen, roots):
    """Rebuild line evidence from the original Git objects, including any second read."""
    plan, reads = records["plan.json"], records["reads.json"]
    first = plan["first_step"]
    dev = [records[k] for k in ("developer-reads-1.json","developer-reads-2.json") if k in records]
    require(0 < len(reads) <= MAX_PROOFS and all(0 < len(row) <= MAX_SOURCES for row in dev),
            "草稿的源码读取记录无效。")
    paths = [r["path"] for r in reads]
    require(len(paths) == len(set(paths)), "协调者读取记录包含重复路径。")
    files = blobs(repo,base,set(paths).union(*dev))
    proofs, rows = {}, {}
    for ref, row in enumerate(reads,1):
        name, path = row["module"], safe_path(row["path"])
        production, test = roots[name]
        body = files[path][0]
        require(row["ref"] == ref and len(body) == row["bytes"] and sha(body) == row["sha256"],
                "草稿的源码读取记录与原提交不一致。")
        module = rows.setdefault(name, {"production":set()})
        if allowed_edit(path, production, "developer"):
            module["production"].add(path)
        else:
            require(allowed_edit(path, test, "tester"), "原提交文件不属于记录的模块。")
        lines = body.decode().splitlines()
        require(all(type(n) is int and 1 <= n <= len(lines) for n in row["lines"]), "草稿引用的行号无效。")
        proofs[ref] = dict(module=name,path=path,lines={n:lines[n-1].strip()[:260] for n in row["lines"]})

    criteria = {a["id"]:a["verification"] for a in frozen["contract"]["acceptance"]}
    chosen = first["acceptance_ids"]
    # Older discovery included cross-cutting policy IDs alongside implementation IDs.
    # Keep those constraints, but never grant them a source-backed behavior verdict.
    executable = [k for k in chosen if criteria[k] != "policy"]
    checked = _plan(dict(affected=plan["affected"],first_step={**first,"acceptance_ids":executable}),
                    proofs, rows, set(criteria))
    require(checked["affected"] == plan["affected"] and checked["first_step"]["source_paths"] == first["source_paths"]
            and plan["deferred_ids"] == sorted(set(criteria)-set(chosen)) and len(set(chosen)) == len(chosen),
            "草稿的引用、首步或剩余验收范围不一致。")
    require(set(dev[0]) == set(first["source_paths"]) and set(dev[0]) <= set(dev[-1]),
            "开发岗的首次读取或补读与核实范围不一致。")
    for batch in dev:
        for path, receipt in batch.items():
            body = files[path][0]
            require(allowed_edit(path, roots[first["module"]][0], "developer")
                    and receipt == dict(bytes=len(body),sha256=sha(body)), "开发岗读取记录与原提交不一致。")


def _collect(job, request, previous, focus_id):
    checkpoint, result = previous["_discovery"], previous["result"]
    require(previous["state"] == "finished" and previous["run_id"] == job.name
            and result["status"] == "development_draft" and result["profile"] == "android"
            and previous["_request_sha256"] == request_digest(request), "只能接续指定原单的已完成 Android 草稿。")
    directory = artifacts(job, {"_discovery":checkpoint})
    frozen = load_frozen(job, request, checkpoint)
    base, module = checkpoint["base_commit"], result["module"]
    repo = Path(request["config"]["workspace"]).expanduser().resolve(strict=True)
    answers = previous.get("_previous_answers", []) + ([previous["_answer"]] if "_answer" in previous else [])
    require(answers == frozen["clarifications"], "草稿与原单澄清记录不一致。")
    require(focus_id is None or any(a["id"] == focus_id and a["verification"] != "policy"
                                    for a in frozen["contract"]["acceptance"]),
            "指定的子任务必须来自原合同中的行为验收条件。")
    raw = {k:_data(directory/k) for k in ("checkpoint.json","report.json","plan.json","reads.json",
                                          "developer-reads-1.json","developer.json","calls.json","draft.patch")}
    for name in ("developer-reads-2.json","declarations.json","test-preflight.json","draft-test-route.json"):
        path = directory/name
        if path.is_symlink() or path.exists():
            raw[name] = _data(path)
    records = {k:json.loads(v) for k,v in raw.items() if k.endswith(".json")}
    plan, developer = records["plan.json"], records["developer.json"]
    first, calls = plan["first_step"], records["calls.json"]
    require(records["checkpoint.json"] == checkpoint and records["report.json"] == result
            and developer["base_commit"] == result["base_commit"] == base and first["module"] == module
            and first["reason"] == result["reason"] and result["acceptance_ids"] == first["acceptance_ids"]
            and result["deferred_ids"] == plan["deferred_ids"]
            and records.get("declarations.json") == plan.get("qualified_declarations"),
            "开发草稿与原发现检查点、首步计划或工单报告不一致。")
    draft_hash = sha(raw["draft.patch"])
    require(result["draft_sha256"] == developer["draft_sha256"] == draft_hash, "草稿补丁摘要不一致。")
    paths = result["changed_sources"]
    require(isinstance(paths, list) and 1 <= len(paths) <= MAX_SOURCES
            and paths == developer["changed_sources"] and developer["decision"].strip(),
            "草稿与开发者交付清单不一致。")
    paths = [safe_path(valid_path(path)) for path in paths]
    require(len({path.casefold() for path in paths}) == len(paths), "草稿清单存在重复或大小写冲突。")
    last = previous["_meter"]["calls"][-1]
    require(calls[-1]["role"] == last["role"] == calls[-1]["receipt"]["role"] == "developer"
            and last["status"] == "succeeded" and last["usage"] == calls[-1]["receipt"]["usage"]
            and sum(c["role"]=="developer" and "receipt" in c for c in calls)
                == 1 + ("developer-reads-2.json" in records), "草稿缺少一致的开发岗位调用回执。")

    roots = {p["path"]:_roots(p) for p in frozen["model"]["projects"]}
    prod, tests = roots[module]
    require(all(allowed_edit(path,prod,"developer") for path in paths),
            "草稿超出首步模块的生产源码范围，当前入口不支持跨模块草稿。")
    enforce(frozen["standards"]["machine_rules"], paths)
    _check_plan(repo, base, records, frozen, roots)
    last_reads = records.get("developer-reads-2.json", records["developer-reads-1.json"])
    before, changed = _extract(repo, base, paths, raw["draft.patch"], last_reads)
    changes = source_delta(before, changed)
    require(developer.get("changes", changes) == changes, "草稿的逐文件摘要或变更类型不一致。")
    sources = {path:body.decode() for path,(body,_) in changed.items()}
    root = next(r for r in prod if paths[0].startswith(r+"/"))
    pin = dict(base_commit=base, module=module, draft_sha256=draft_hash, source_path=paths[0],
               production_root=root, test_roots=tests, focus_id=focus_id, acceptance_ids=result["acceptance_ids"],
               hashes={k:sha(v) for k,v in raw.items()}, acceptance_count=checkpoint["acceptance_count"],
               clarification_count=checkpoint["clarification_count"])
    from android_test_route import draft_route
    project = next(p for p in frozen["model"]["projects"] if p["path"] == module)
    route = draft_route(project, sources, changes)
    require(records.get("draft-test-route.json", route) == route, "草稿复核选择的测试方式已改变。")
    if route["kind"] != "offline-jvm":
        require(route["kind"] == "gradle", route["reason"])
        require(focus_id is None or focus_id in result["acceptance_ids"], "原生测试限于已交付草稿的验收范围。")
        pin.update(changes=changes, test_route=route)
    pin["pin_id"] = sha(canonical([job.name, request_digest(request), previous, pin]))
    return pin, {**frozen, "sources":sources, "originals":before, "draft_patch":raw["draft.patch"],
                 "developer_decision":developer["decision"], "plan":plan, "production_root":root,
                 "production_roots":prod, "test_roots":tests, "focus_id":focus_id}


def _read(job, request, previous, focus_id):
    try:
        return _collect(job,request,previous,focus_id)
    except WorkflowError:
        raise
    except (TypeError, KeyError, IndexError, AttributeError, ValueError, OSError, TimeoutExpired):
        raise WorkflowError("Android 草稿或原单材料不完整、格式无效或已改变。") from None


def freeze_draft(job, request, previous, focus_id=None):
    """Issue a read-only identity from an immutable discovery receipt."""
    return _read(job,request,previous,focus_id)[0]


def load_draft(job, request, pin, previous):
    """Check the same status and buffers, independently of the running worker status."""
    require(isinstance(pin,dict), "缺少 Android 草稿检查点。")
    verified, documents = _read(job,request,previous,pin.get("focus_id"))
    require(all(k in pin and pin[k] == v for k,v in verified.items()), "Android 草稿或选定的子任务与预览不一致。")
    return documents
