"""Pin the exact new Kotlin file produced by one completed discovery attempt."""
import json
import re
from pathlib import Path
from subprocess import TimeoutExpired
from tempfile import TemporaryDirectory

from adapters.android.android_engine import MAX_PATCH, allowed_edit, valid_path
from android_discovery_checkpoint import load_frozen
from android_scope import MAX_PROOFS, MAX_SOURCES, SOURCE_BUDGET, _plan, require
from archive_job import _data
from common import WorkflowError, blobs, canonical, git, safe_path, sha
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


def _extract(repo, base, path, patch):
    """Apply only to an empty temporary index. Never check out a path from the patch."""
    require(0 < len(patch) <= MAX_PATCH, "开发草稿为空或超过补丁上限。")
    key = path.casefold()
    tree = git(repo,"ls-tree","-r","--name-only","-z",base).stdout.decode().split("\0")
    for other in tree:
        name = other.casefold()
        require(not (name == key or name.startswith(key+"/") or key.startswith(name+"/")),
                "只接受原基线上不存在的新增 Kotlin 文件。")
    with TemporaryDirectory(prefix="polyflow-draft-index-") as index:
        git(index, "init", "--bare", "--template=", "-q")
        git(index, "apply", "--cached", "--whitespace=nowarn", "-", data=patch)
        files = git(index, "ls-files", "--stage", "-z").stdout.split(b"\0")
        require(len(files) == 2 and files[0].startswith(b"100644 ") and files[0].endswith(b" 0\t"+path.encode()),
                "草稿必须只新增指定的单个普通 Kotlin 文件。")
        diff = git(index, "diff", "--cached", "--no-ext-diff", "--no-textconv", "--full-index", "--binary").stdout
        require(diff == patch, "草稿含有未登记的改动或额外内容。")
        body = git(index, "show", ":" + path).stdout
    require(0 < len(body) <= SOURCE_BUDGET and body.strip() and b"\0" not in body, "开发草稿并非有效的文本源码。")
    text = body.decode("utf-8")
    # Reject obvious non-JVM drafts early. Only the isolated compiler and
    # classpath can prove that the actual code has no missing dependencies.
    require(not re.search(r"(?m)^\s*import\s+(android|androidx|com\.google\.protobuf|io\.grpc)\.",text),
            "当前子任务只支持无需 Android 和后端协议的 Kotlin 源码。")
    return text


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
    for name in ("developer-reads-2.json","declarations.json"):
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
    require(result["draft_sha256"] == developer["draft_sha256"] == draft_hash
            and len(result["changed_sources"]) == 1 and result["changed_sources"] == developer["changed_sources"]
            and developer["decision"].strip(), "草稿摘要或开发者交付清单不一致。")
    last = previous["_meter"]["calls"][-1]
    require(calls[-1]["role"] == last["role"] == calls[-1]["receipt"]["role"] == "developer"
            and last["status"] == "succeeded" and last["usage"] == calls[-1]["receipt"]["usage"]
            and sum(c["role"]=="developer" and "receipt" in c for c in calls)
                == 1 + ("developer-reads-2.json" in records), "草稿缺少一致的开发岗位调用回执。")

    roots = {p["path"]:_roots(p) for p in frozen["model"]["projects"]}
    path = safe_path(valid_path(result["changed_sources"][0]))
    prod, tests = roots[module]
    require(path.endswith(".kt") and allowed_edit(path,prod,"developer") and tests,
            "仅支持已登记模块中的单一 Kotlin 生产草稿和独立单测目录。")
    root = next(r for r in prod if path.startswith(r+"/"))
    enforce(frozen["standards"]["machine_rules"],[path])
    _check_plan(repo, base, records, frozen, roots)
    text = _extract(repo,base,path,raw["draft.patch"])
    pin = dict(base_commit=base, module=module, draft_sha256=draft_hash, source_path=path,
               production_root=root, test_roots=tests, focus_id=focus_id, acceptance_ids=result["acceptance_ids"],
               hashes={k:sha(v) for k,v in raw.items()}, acceptance_count=checkpoint["acceptance_count"],
               clarification_count=checkpoint["clarification_count"])
    pin["pin_id"] = sha(canonical([job.name, request_digest(request), previous, pin]))
    return pin, dict(sources={path:text},contract=frozen["contract"],standards=frozen["standards"],
                     clarifications=answers, plan=plan, production_root=root, test_roots=tests,focus_id=focus_id)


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
