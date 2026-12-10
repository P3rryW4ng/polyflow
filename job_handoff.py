"""Summarize public job status for both the project console and CLI."""
from pathlib import Path
import re
import subprocess

from common import git


UNKNOWN = "未知"
BASELINE_DONE = "baseline_satisfies_requirement"


def _commit(value):
    return value if isinstance(value, str) and re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", value) else None


def _review(record):
    verification = record.get("verification")
    review = verification.get("review") if isinstance(verification, dict) else None
    return review if isinstance(review, dict) else {}


def _record(path):
    from archive_job import _json
    try:
        value = _json(path)
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _copy_head(workspace):
    """Verify the live checkout without updating its index or running external filters."""
    from managed_worktrees import _no_external_filters
    try:
        if workspace.resolve(strict=True) != workspace:
            return None, None
        top = git(workspace, "rev-parse", "--show-toplevel").stdout.decode().strip()
        if Path(top) != workspace:
            return None, None
        _no_external_filters(workspace)
        head = git(workspace, "rev-parse", "--verify", "HEAD^{commit}").stdout.decode().strip()
        dirty = bool(git(workspace, "status", "--porcelain=v1", "-z", "--untracked-files=all",
                         "--ignore-submodules=none").stdout)
        if git(workspace, "rev-parse", "--verify", "HEAD^{commit}").stdout.decode().strip() == head:
            return _commit(head), dirty
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return None, None


def _product_delivery(job, config, response):
    """Recover progress from the staged Android console's public receipts."""
    report = response.get("result", {})
    if (config.get("android_product_scope") is not True or response["state"] != "finished"
            or report.get("status") != "ready_for_baseline" or not _commit(report.get("base_commit"))):
        return {}
    artifacts = job / "artifacts"
    binding = (job.name, report["base_commit"])
    delivery = _record(artifacts / "delivery" / "product-status.json")
    if (delivery.get("run_id"), delivery.get("base_commit")) == binding:
        return delivery
    baseline = _record(artifacts / "android-baseline-checkpoint.json")
    if ((baseline.get("run_id"), baseline.get("base_commit")) == binding
            and baseline.get("phase") == BASELINE_DONE):
        return {"status": BASELINE_DONE}
    return {}


def _tested_candidate(delivery):
    tests = delivery.get("actual_tests", {})
    candidate = tests.get("candidate")
    if not isinstance(candidate,dict):
        return None
    executed, failures, skipped = (candidate.get(key) for key in ("executed","failures","skipped"))
    errors = candidate.get("errors")
    if (any(type(value) is not int or value < 0 for value in (executed,failures,skipped,errors))
            or executed == 0 or failures+errors > executed):
        return None
    source = "Gradle/JUnit" if "gradle_tasks" in tests else "测试回执"
    result = "全部通过" if failures==errors==skipped==0 and candidate.get("status")=="passed" else (
        f"{executed-failures-errors} 项通过、{failures+errors} 项失败，另有 {skipped} 项跳过")
    return f"测试岗实测（{source}）：执行 {executed} 项，{result}"


def summarize(job, config, response, *, original_writeback=None, review_mismatch=None):
    report = response.get("result", {})
    state = response["state"]
    target = response.get("writeback_target", {}).get("path")
    candidate = _commit(response.get("candidate_commit") or report.get("candidate_commit"))
    review = _review(response)
    review_commit = _commit(review.get("commit"))
    code = None
    phase, message = "unknown", "当前交付阶段未知"
    product = _product_delivery(job, config, response)
    result = product.get("status") or report.get("status")

    if state in {"archived", "archiving"}:
        phase = state
        message = "工单已归档" if state == "archived" else "工单归档中"
        if response.get("release_commit"):
            code = "发布提交 " + response["release_commit"]
        review_commit = _commit(response.get("review_commit"))
    elif state == "finished" and result == BASELINE_DONE:
        phase, message = BASELINE_DONE, "原版已满足，本单没有生成代码改动"
        code, candidate, review_commit = "无代码改动", None, None
        original_writeback = "not_needed"
    elif recorded := _commit(product.get("candidate_commit")):
        review = _review(product)
        review_commit = _commit(review.get("commit"))
        workspace = Path(config["workspace"])
        candidate, dirty = _copy_head(workspace)
        # In these consoles the project itself was the candidate copy. Only an
        # explicit, separately registered write-back target identifies another checkout.
        target = target if response.get("writeback_target", {}).get("kind") == "copy" else None
        if candidate is not None:
            code = f"独立副本 {workspace}"
        if product.get("writeback") == "not_applied":
            original_writeback = "not_applied"
        if candidate is not None and (dirty or candidate != recorded
                                      or (review_commit and candidate != review_commit)):
            phase, message = "needs_revalidation", "当前候选待重新验收"
        elif (candidate and candidate == recorded == review_commit and review.get("approved") is True
              and result == "awaiting_writeback_confirmation"):
            if original_writeback == "not_applied":
                phase, message = result, "副本中的代码已修改，终审通过，待确认写回"
            else:
                phase, message = "verified", "副本中的代码已修改，终审通过，写回状态未知"
    elif review_mismatch:
        candidate, review_commit = review_mismatch
        phase, message = "needs_revalidation", "当前候选待重新验收"
    elif state == "finished" and "delivery" in response:
        from archive_job import _regular
        target_kind = response["writeback_target"]["kind"]
        storage = Path(response["artifacts_dir"]) if "artifacts_dir" in response else (
            job / f"revision-v{response['version']}" / "artifacts")
        bundle = report.get("bundle")
        code = str(storage / "change.patch")
        if isinstance(bundle, str) and Path(bundle).is_relative_to(storage) and ".." not in Path(bundle).parts:
            try:
                _regular(Path(bundle))
            except (OSError, ValueError):
                pass
            else:
                code = f"Git bundle {bundle}，补丁 {code}"
        writeback = response.get("writeback")
        if writeback == "applied":
            phase, message = "written_back", "已写回副本" if target_kind == "copy" else "已写回原工作区"
            code = f"{target}，交付证据 {code}"
        elif writeback == "not_applied":
            phase, message = "awaiting_writeback_confirmation", "终审通过，待确认写回"
        else:
            phase, message = "verified", "终审通过，写回状态待核对"
    elif state == "running":
        phase, message = state, "工单执行中"
    elif state == "failed":
        phase, message = state, "工单执行失败"
    elif result in {"subtasks_passed", "dual_subtasks_passed"}:
        phase, message = "branch_delivered", "已交付本地功能分支"
        candidate = _commit(report.get("final_commit"))
        if report.get("branch"):
            code = f"本地分支 {report['branch']}"
        if result == "dual_subtasks_passed":
            review_commit = _commit(report.get("review", {}).get("commit"))
    elif result in {"ready_for_baseline", "paused_before_development", "needs_clarification",
                    "needs_changes", "blocked"}:
        phase = result
        message = {"ready_for_baseline": "准备验证基线", "paused_before_development": "开发前暂停",
                   "needs_clarification": "等待需求澄清", "needs_changes": "交付待修改", "blocked": "交付受阻"}[result]

    writeback_labels = {"applied": "已写回", "not_applied": "未写回", "not_needed": "未写回（无代码改动）"}
    writeback = writeback_labels.get(original_writeback, UNKNOWN)
    delivery = response.get("delivery", {})
    subject = delivery.get("acceptance_subject")
    lines = [message]
    if subject and subject["kind"] == "patch_snapshot":
        lines.extend(("验收对象：补丁快照", f"候选标识：{subject.get('candidate_id') or UNKNOWN}",
                      f"测试证据号：{subject.get('evidence_id') or UNKNOWN}"))
    elif subject and subject["kind"] == "git_commit":
        lines.append("验收对象：Git 提交")
    if subject:
        tested = _tested_candidate(delivery)
        if tested:
            lines.append(tested)
        elif "gradle_tasks" in delivery["actual_tests"]:
            lines.append(f"测试岗实测（Gradle/JUnit）：执行项数{UNKNOWN}")
    lines.extend((f"代码保存位置：{code or UNKNOWN}", f"原工作区写回：{writeback}"))
    if not subject or subject["kind"] != "patch_snapshot":
        lines.extend((f"候选提交：{candidate or ('无' if phase == BASELINE_DONE else UNKNOWN)}",
                      f"终审提交：{review_commit or ('无' if phase == BASELINE_DONE else UNKNOWN)}"))
    lines.append(f"写回目标：{target or UNKNOWN}")
    reply = "\n".join(lines)
    delivery_review = delivery.get("review")
    if isinstance(delivery_review, dict):
        cost = delivery_review.get("maintenance_cost")
        cost_status = "未采集" if "maintenance_cost" not in delivery_review else UNKNOWN
        if isinstance(cost, dict) and cost.get("status") in ("已说明", "有遗漏", "不适用"):
            cost_status = cost["status"]
        reply += f"\n维护成本：{cost_status}"
    return {"phase": phase, "code_location": code, "original_writeback": original_writeback
            if original_writeback in writeback_labels else "unknown",
            "candidate_commit": candidate, "review_commit": review_commit,
            "writeback_target": target, "reply": reply,
            **({"acceptance_subject":subject} if subject else {})}
