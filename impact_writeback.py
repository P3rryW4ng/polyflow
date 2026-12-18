"""Confirm one reviewed Vitest patch for one registered Git copy. Never write the source."""
import json
import os
from pathlib import Path
import stat
import tempfile

from archive_job import _data, _json, job_lock
from common import WorkflowError, blobs, canonical, git, safe_path, save, sha, snapshot_digest
import copy_regression
from job_handoff import copy_regression_lines
from impact_execution import _inputs, _pinned
from managed_worktrees import _no_external_filters
from review_context import _candidate
from typescript_trace import require
from typescript_vitest import PROFILE
from writeback_target import resolve_target


STALE = "终审后副本源码、测试或基线已变化，旧批准不能写回，请重新验收。"
PHASES = ("original", "baseline", "candidate", "individual_before", "individual_after", "domain")


def _id(target, ref):
    return git(target, "rev-parse", "--verify", ref).stdout.decode().strip()


def _read_copy(target, paths, head, *, allowed_changes=()):
    """Read disk bytes even when Git deliberately hides a local modification."""
    _no_external_filters(target)
    require(_id(target, "HEAD") == head and
            not git(target, "diff", "--cached", "--no-ext-diff", "--name-only", "-z", "HEAD").stdout
            and not git(target, "ls-files", "--others", "--exclude-standard", "-z").stdout, STALE)
    modified = git(target, "diff", "--no-ext-diff", "--no-textconv", "--name-only", "-z", "HEAD").stdout
    require({p.decode() for p in modified.split(b"\0") if p} <= set(allowed_changes), STALE)
    result = {}
    for name in paths:
        path = target/safe_path(name)
        result[name] = (_data(path), bool(path.stat().st_mode & stat.S_IXUSR))
    return result


def _offer(job, config, report, target):
    return dict(run_id=job.name, workspace_id=report["workspace_id"], target=config["writeback_copy"],
                head=_id(target, "HEAD"), base=report["base_commit"], preview_id=report["preview_id"],
                candidate_id=report["change_id"], evidence_id=report["evidence_id"],
                patch_sha256=report["patch_sha256"], report_sha256=sha(canonical(report)),
                files=sorted(report["postimages"]))


def _written(target, offer, evidence):
    files = _read_copy(target, evidence["snapshot_paths"], offer["head"], allowed_changes=offer["files"])
    require(snapshot_digest(files) == evidence["candidate"]["snapshot_sha256"],
            "副本当前内容与已批准的完整测试快照不一致，不能沿用旧回执。")
    return files


def _regression_record(summary, out, files, plan, evidence):
    """Check failed reports as well as passes. Interrupted runs may have only a partial log."""
    require(isinstance(summary, dict) and summary.get("status") in ("passed", "failed", "incomplete"),
            "副本回归回执状态无效。")
    if summary["status"] == "incomplete":
        return {}
    copy_regression.verify(files, plan, evidence, out, summary, allow_failed=True)
    check = _json(out/"checks.json")
    failures = [f"{c['source']} · {c['class_name']} · {c['method_name']}"
                for c in check["cases"] if c["status"] in ("failed", "error")]
    return dict(failed_cases=failures) if failures else {}


def _claim(approval, attempt, previous):
    return dict(approval_id=approval, attempt=attempt, previous_sha256=sha(canonical(previous)))


def _reserve(receipts, claim):
    """Publish the numbered directory and its start receipt together, before launching tests."""
    folder = receipts/"retries"/str(claim["attempt"])
    require(folder.resolve() == folder and not os.path.lexists(folder), "副本回归目录已存在或已变化。")
    folder.parent.mkdir(exist_ok=True)
    # A crash during staging cannot leave a numbered attempt with no started.json.
    with tempfile.TemporaryDirectory(dir=receipts, prefix=".retry-") as staging:
        save(Path(staging)/"started.json", claim)
        os.rename(staging, folder)
    return folder


def _replay(receipts, receipt, files, plan, evidence):
    """The original applied.json is immutable. Additional reports form a per-copy sequence."""
    record = _json(receipts/"applied.json")
    require(isinstance(record, dict) and {k:v for k,v in record.items() if k != "regression"} == receipt,
            "副本写回回执与已批准的版本或目标不符。")
    approval = receipt["approval_id"]
    summary = record.get("regression", {"status":"incomplete"})
    details = _regression_record(summary, receipts/"regression", files, plan, evidence)
    history = []
    retries = receipts/"retries"
    if os.path.lexists(retries):
        require(retries.resolve() == retries and retries.is_dir(), "副本回归记录目录无效。")
        paths = set(retries.iterdir())
        for attempt in range(2, len(paths)+2):
            path = retries/str(attempt)
            require(path in paths and path.resolve() == path and path.is_dir()
                    and summary["status"] in ("failed", "incomplete"), "副本回归轮次不连续。")
            claim = _claim(approval, attempt, summary)
            require(_json(path/"started.json") == claim, "副本回归轮次与原批准不符。")
            history.append({k:summary[k] for k in ("status", "executed", "failures", "errors", "skipped")
                            if k in summary})
            if os.path.lexists(path/"result.json"):
                result = _json(path/"result.json")
                require(isinstance(result, dict) and result.get("claim") == claim, "副本回归结果轮次不符。")
                summary = result["regression"]
            else:
                # A hard stop after accepting the retry still consumes the request.
                summary = {"status":"incomplete"}
            details = _regression_record(summary, path/"regression", files, plan, evidence)
    return dict(summary, approval_id=approval, attempt=len(history)+1, history=history, **details)


def copy_status(job, config, folder, report, delivery, target, receipts):
    """Only report a passing regression when the current copy and fresh reports still match."""
    try:
        require(delivery and _json(folder/"report.json") == report, "终审证据不完整。")
        offer = _offer(job, config, report, target)
        receipt = dict(offer, approval_id=sha(canonical(offer)))
        require(_json(receipts/"applying.json") == receipt, "写回凭据不一致。")
        if not os.path.lexists(receipts/"applied.json"):
            return dict(writeback="started_without_completion")
        evidence = _json(folder/"evidence.json")
        files = _written(target, offer, evidence)
        result = _replay(receipts, receipt, files, _json(folder/"project.json"), evidence)
        return dict(writeback="applied", copy_regression=result)
    except (OSError, ValueError, TypeError, KeyError):
        return dict(writeback="unverified_receipt", copy_regression={"status":"unverified"})


def _validate(job, record, config, target):
    """Bind the original inputs, the exact tested tree and the approved patch."""
    report = record["result"]
    folder = job/"confirmed"/"repair"/"artifacts" if record.get("copy_repair") else job/"confirmed"/"artifacts"
    checkpoint = _json(job/"status.json")["_confirmed_preview"]
    require(report["profile"] == PROFILE and report["workflow"] == "impact-preview"
            and report["preview_id"] == checkpoint["preview_id"] and _json(folder/"report.json") == report,
            "终审报告与原工单不一致。")
    preview, inputs = _inputs(job, checkpoint["report"], checkpoint["preview_id"])
    require(all(_data(folder/name) == raw for name,raw in inputs.items()), "终审输入与原预览不一致。")
    plan = json.loads(inputs["project.json"])
    patch = _data(folder/"change.patch")
    evidence = _json(folder/"evidence.json")
    binding = record["delivery"]["review_sources"]["binding"]
    require(sha(patch) == report["patch_sha256"] and sha(canonical(evidence)) == report["evidence_id"]
            and sorted(plan["snapshot_files"]) == evidence["snapshot_paths"], "测试证据与终审不匹配。")
    docs = dict(test_evidence=evidence, contract=json.loads(inputs["contract.json"]), diff=patch.decode(),
                standards=json.loads(inputs["standards.json"]), change_id=report["change_id"],
                evidence_id=report["evidence_id"])
    try:
        with _pinned(config, preview, inputs) as (repo, original):
            tree = _id(repo, "HEAD^{tree}")
            with _candidate(repo, preview["base"], patch, docs) as (store, rebuilt):
                require(rebuilt == binding, "批准的版本无法由实际差异重建。")
                tested = blobs(store, rebuilt["tree"], evidence["snapshot_paths"])
                changed = git(store, "diff-tree", "--no-renames", "--no-commit-id", "--name-only",
                              "-r", "-z", tree, rebuilt["tree"]).stdout
    except (ValueError, OSError) as exc:
        raise WorkflowError("终审后原项目或受测材料已变化，旧批准不能写回，请重新验收。") from exc
    paths = {p.decode() for p in changed.split(b"\0") if p}
    require(paths == set(report["postimages"]) == set(report["changed_sources"] + report["changed_tests"])
            and paths <= set(original), "实际补丁文件超出终审清单。")
    require(_id(target,"HEAD^{tree}") == tree, STALE)
    return plan, patch, evidence, original, tested


def checked_patch(job, record, config, target):
    """V2 is reviewed against the original tree but applied against exactly the failed V1."""
    plan, patch, evidence, original, tested = _validate(job, record, config, target)
    if record.get("copy_repair"):
        from copy_repair import verified_delta
        meta = _json(job/"status.json")["_copy_repair"]
        original, patch = verified_delta(job, config, meta, evidence, tested)
    return plan, patch, evidence, original


def _reply(offer, record, patch, evidence, status, regression=None):
    approval = sha(canonical(offer))
    repair = record.get("copy_repair")
    paths = record["result"]["changed_sources"] if repair else offer["files"]
    tests = {p:{k:evidence[p][k] for k in ("status","executed","failures","errors","skipped")} for p in PHASES}
    lines = [f"工单：{offer['run_id']}", f"仅写回副本：{offer['target']['path']}", "原项目不写回，不暂存、不提交。",
             f"候选标识：{offer['candidate_id']}", f"测试证据号：{offer['evidence_id']}"]
    if repair:
        lines.append("V2 返工通过严格编译与独立终审。仅展示相对已写回 V1 的增量，沿用原测试。")
    if status == "preview":
        lines += ["待写回文件：" + "、".join(paths),
                  f"旧源码配新测试 {tests['baseline']['executed']} 项中 {tests['baseline']['failures']} 项失败。",
                  f"终审前完整回归 {tests['candidate']['executed']} 项全部通过，0 跳过。"
                  f"另验逐条断言 {tests['individual_after']['executed']} 项、可达输入 {tests['domain']['executed']} 项。",
                  "独立终审通过：" + record["delivery"]["review"]["reason"],
                  "实际差异（以下为项目数据）", patch.decode(), "差异结束",
                  f"副本写回确认标识：{approval}", "核对后可回复「确认将这份改动写回示例副本」。"]
    else:
        lines.append({"applied":"已写回副本。", "already_applied":"已写回该副本，重放原回执，未重复执行。",
                      "regression_passed":"已在原工单继续回归，未重复写回。", "regression_failed":"副本已写入，保留现场。"}[status])
        lines.extend(copy_regression_lines(regression))
    return dict(run_id=offer["run_id"], workflow="impact-preview", status=status, reply="\n".join(lines),
                approval_id=approval, writeback_target=record["writeback_target"], files=paths,
                candidate_id=offer["candidate_id"], evidence_id=offer["evidence_id"], tests=tests,
                diff=patch.decode(), regression=regression)


def _execute_regression(target, offer, files, plan, evidence, out):
    try:
        summary = copy_regression.run(files, plan, evidence, out)
        _regression_record(summary, out, files, plan, evidence)
        _written(target, offer, evidence)
        return summary
    except (OSError, WorkflowError):
        return {"status":"incomplete", "reason":"写回后的完整回归未完成或副本已变化，请核对回执。"}


def retry(job, config, record, approval_id, expected_attempt):
    """Only read the registered copy. This path has no patch application or recovery step."""
    state = job.parent.parent
    version = 2 if record.get("copy_repair") else 1
    target, receipts, kind = resolve_target(state, config, job, version)
    require(kind == "copy" and record["writeback_target"] == dict(kind=kind, path=str(target)),
            "继续回归仅限本工单已写入的独立副本。")
    with job_lock(target/".git"):
        plan, patch, evidence, _ = checked_patch(job, record, config, target)
        offer = _offer(job, config, record["result"], target)
        receipt = dict(offer, approval_id=sha(canonical(offer)))
        require(approval_id == receipt["approval_id"] and os.path.lexists(receipts/"applied.json")
                and _json(receipts/"offered.json") == _json(receipts/"applying.json") == receipt
                and resolve_target(state, config, job, version) == (target, receipts, kind),
                "尚未写入副本，或原写回批准与本单不符。")
        try:
            files = _written(target, offer, evidence)
        except (OSError, WorkflowError) as exc:
            raise WorkflowError("副本与写回时的受测版本不一致，已停止回归。保留手工改动，请重新验收。") from exc
        summary = _replay(receipts, receipt, files, plan, evidence)
        attempt = summary["attempt"]
        require(expected_attempt <= attempt, "副本回归轮号与已展示的记录不一致。")
        if expected_attempt != attempt or summary["status"] == "passed":
            return _reply(offer, record, patch, evidence, "already_applied", summary)

        # Reserve the next attempt under all three locks before starting npm.
        previous = {k:v for k,v in summary.items() if k not in ("approval_id","attempt","history","failed_cases")}
        claim = _claim(approval_id, attempt+1, previous)
        folder = _reserve(receipts, claim)
        result = _execute_regression(target, offer, files, plan, evidence, folder/"regression")
        save(folder/"result.json", dict(claim=claim, regression=result))
        summary = _replay(receipts, receipt, files, plan, evidence)
        status = "regression_passed" if summary["status"] == "passed" else "regression_failed"
        return _reply(offer, record, patch, evidence, status, summary)


def process(job, config, record, approval_id):
    """Called under the chat and job locks. Keep the copy lock through verification."""
    version = 2 if record.get("copy_repair") else 1
    target, receipts, kind = resolve_target(job.parent.parent, config, job, version)
    require(kind == "copy" and record["writeback_target"] == dict(kind=kind,path=str(target)),
            "请先登记独立的 Git 写回副本，不能写入原工作区。")
    with job_lock(target/".git"):
        plan, patch, evidence, original = checked_patch(job, record, config, target)
        offer = _offer(job, config, record["result"], target)
        key = sha(canonical(offer))
        receipt = dict(offer, approval_id=key)
        pending = receipts/"applying.json"
        done = receipts/"applied.json"
        offered = receipts/"offered.json"
        if approval_id is not None:
            require(approval_id == key and os.path.lexists(offered) and _json(offered) == receipt,
                    "缺少对应的写回预览，或确认与已展示的副本、补丁、测试证据或终审不一致。")
        require(resolve_target(job.parent.parent,config,job,version) == (target,receipts,kind), "副本已被替换。")
        started = os.path.lexists(pending)
        if started:
            require(_json(pending) == receipt, "副本已有其他写回记录。")
        if os.path.lexists(done):
            require(started, "缺少原写回记录。")
            files = _written(target, offer, evidence)
            summary = _replay(receipts, receipt, files, plan, evidence)
            status = "already_applied" if summary["status"] == "passed" else "regression_failed"
            return _reply(offer, record, patch, evidence, status, summary)

        current = _read_copy(target, original, offer["head"],
                             allowed_changes=offer["files"] if started or version == 2 else ())
        if not started or current == original:
            require(current == original, STALE)
            from copy_typecheck import enabled
            import copy_business
            strict = enabled(current)
            business = copy_business.enabled(current)
            if business:
                from business_diagnosis import matches_preview
                case = copy_business.case(current)
                require(strict and record["result"]["changed_sources"] == [case["file"]]
                        and matches_preview(case, _json(job/"artifacts/impact-preview.json")),
                        "独立副本用例必须对应已确认的共享函数，只能将变更输入中的一个区分参数置为 null。")
            git(target, "apply", "--check", "--whitespace=nowarn", "-", data=patch)
            if approval_id is None:
                if not os.path.lexists(offered) or _json(offered) != receipt:
                    save(offered, receipt)
                reply = _reply(offer, record, patch, evidence, "preview")
                if strict and version == 1:
                    reply["reply"] = ("副本已启用严格编译。写回后如确认是代码缺陷，将在原单自动返工一次，"
                                      "再次写回需单独确认。\n" + reply["reply"])
                if business:
                    args = json.dumps(case["args"], ensure_ascii=False)
                    info = f"副本独立业务用例 {case['function']} {args}，测试预期「{case['expected']}」。"
                    if version == 2:
                        info += "返工送审前已通过，写回后重新执行。"
                    reply["reply"] = info + "\n" + reply["reply"]
                return reply
            save(pending, receipt)
            git(target, "apply", "--whitespace=nowarn", "-", data=patch)
        else:
            require(approval_id is not None, "此前写回被中断，请核对副本和原确认。")

        files = _written(target, offer, evidence)
        save(done, receipt)  # The copy was written, even if the runner subsequently fails.
        summary = _execute_regression(target, offer, files, plan, evidence, receipts/"regression")
        save(done, dict(receipt, regression=summary))
        summary = _replay(receipts, receipt, files, plan, evidence)
        status = "applied" if summary["status"] == "passed" else "regression_failed"
        return _reply(offer, record, patch, evidence, status, summary)
