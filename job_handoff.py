"""Summarize public job status for both the project console and CLI."""
from pathlib import Path
import re
import subprocess

from common import git


UNKNOWN = "未知"
BASELINE_DONE = "baseline_satisfies_requirement"


def copy_regression_lines(result, *, retry_hint=True):
    """Keep approval-time tests separate from fresh reads of the written copy."""
    attempt = result.get("attempt", 1)
    lines = []
    check = result.get("typecheck")
    if check:
        if check["status"] == "passed":
            lines.append("副本严格类型检查（tsc）：通过")
        else:
            lines.extend(f"副本严格类型检查未通过：{d['file']}:{d['line']} {d['code']} {d['message']}"
                         for d in check["diagnostics"][:5])
    if business := result.get("business"):
        case = business["case"]
        outcome = "通过" if business["status"] == "passed" else "失败"
        lines.append(f"独立副本业务用例{outcome}。{case['function']} 测试预期「{case['expected']}」，"
                     f"实际「{business['actual']}」。")
    if attempt > 1:
        lines.append(f"副本回归第 {attempt} 轮，保留前 {attempt-1} 轮记录。")
    if result.get("status") == "passed":
        lines.append(f"写回后副本完整回归（Vitest）：{result['executed']} 项全部通过，0 跳过")
        return lines
    if result.get("vitest_status") == "passed":
        lines.append(f"副本 Vitest {result['executed']} 项通过，完整回归未通过。")
    elif result.get("status") == "failed":
        lines.append(f"副本第 {attempt} 轮回归未通过。执行 {result['executed']} 项，"
                     f"失败 {result['failures']} 项，错误 {result['errors']} 项，跳过 {result['skipped']} 项。")
        lines.extend("未通过用例：" + case for case in result.get("failed_cases", [])[:5])
    else:
        lines.append("副本已写入，写回后回归未完成或证据不完整，不能视为验收完成。")
    if retry_hint and result.get("approval_id") and result.get("status") in ("failed", "incomplete"):
        lines.append(f"回归轮号：{attempt}，写回确认标识：{result['approval_id']}")
        lines.append("排除故障后可回复「继续副本回归」。只重测本单副本，不重新写入。")
    return lines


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
    confirmation = response.get("impact_confirmation")
    automatic = confirmation and confirmation.get("source") == "automatic"
    copy = confirmation and response.get("writeback_target", {}).get("kind") == "copy"
    if confirmation:
        original_writeback = "not_applied"
        if not copy:
            target = None
    result = product.get("status") or report.get("status")

    if state in {"archived", "archiving"}:
        phase = state
        message = "工单已归档" if state == "archived" else "工单归档中"
        if response.get("release_commit"):
            code = "发布提交 " + response["release_commit"]
        review_commit = _commit(response.get("review_commit"))
    elif state == "finished" and result == "entry_passed" and response.get("android_entry"):
        phase, message = result, "跨模块入口离线回归与独立评审通过，未做设备验收，整单未验收，不可写回"
        code = response["artifacts_dir"]
    elif state == "finished" and result == "batch_passed" and response.get("android_batch"):
        phase, message = result, "离线子任务统一回归与独立评审通过，整单未验收，不可写回"
        code = response["artifacts_dir"]
    elif state == "finished" and result == "native_draft_passed" and response.get("android_slice"):
        phase, message = result, "局部项目原生单测与独立评审通过，待整单集成和设备验收，未写回"
        code = response["artifacts_dir"]
    elif state == "finished" and result == "slice_passed" and response.get("android_slice"):
        phase, message = result, "离线子任务测试与独立评审通过，整单未验收，不可写回"
        code = response["artifacts_dir"]
    elif state == "finished" and result == "needs_revalidation":
        phase, message = result, "子任务待重新验收，不可写回"
    elif state == "finished" and result == "development_draft":
        phase, message = result, "开发岗已交付首步草稿，未测试、未终审，不可写回"
        code = str(Path(response["artifacts_dir"])/"draft.patch")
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
        if confirmation and writeback == "not_applied":
            phase, message = "confirmed_preview_passed", "按已确认的预览完成，独立终审通过，仅交付隔离补丁"
            if automatic:
                message = "自动开发完成，独立终审通过，请验收隔离补丁"
            elif copy:
                message = "独立终审通过，尚未写回副本"
        elif copy and writeback != "applied":
            phase, message = "needs_revalidation", "副本状态或回执待核对，请勿重复写回"
        elif writeback == "applied":
            phase, message = "written_back", "已写回副本" if target_kind == "copy" else "已写回原工作区"
            code = f"{target}，交付证据 {code}"
        elif writeback == "not_applied":
            phase, message = "awaiting_writeback_confirmation", "终审通过，待确认写回"
        else:
            phase, message = "verified", "终审通过，写回状态待核对"
    elif state == "finished" and result == "not_reproduced":
        phase, message = result, "原版已通过复现用例，未派发开发"
        original_writeback = "not_applied"
    elif response.get("automatic") and result == "adapter_needed":
        phase, message = "adapter_needed", "未找到适用的项目测试入口"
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
    if scope := response.get("android_discovery"):
        lines += [f"原基线 {scope['base_commit']}，复用 {scope['acceptance_count']} 条验收条件、{scope['clarification_count']} 条答复。"]
        if result == "development_draft":
            lines.append("首步模块 " + report["module"] + "，依据 " + report["reason"])
        elif report.get("reason") or response.get("error"):
            lines.append(report.get("reason") or response["error"])
    offline = response.get("android_offline", {})
    if offline.get("stopped_reason"):
        lines.append("后续离线阶段已停止：" + offline["stopped_reason"])
    if prior_batch := offline.get("batch"):
        lines.append("已完成离线任务：" + "；".join(
            f"{task['id']}（{'、'.join(task['acceptance_ids'])}）{task['goal']}" for task in prior_batch["tasks"]))
        for category, label in (("protocol", "依赖后端协议"), ("decision", "待业务裁决"), ("integration", "待验证调用方")):
            remaining = [f"{row['id']} {row['reason']}" for row in prior_batch["coverage"]
                         if row["category"] == category and (phase != "entry_passed" or row["id"] != report["focus_id"])]
            if remaining:
                lines.append(label + " · " + "；".join(remaining))
    if entry := response.get("android_entry"):
        lines.append(f"跨模块入口第 {entry['attempt']} 次启动，接入前待集成条件 {entry['integration_count']} 条。")
        if phase == "entry_passed":
            tests = report["tests"]
            limits = report["limits"]
            if isinstance(limits, list):
                limits = "，".join(str(item) for item in limits)
            lines.extend([f"本次范围：{report['focus_id']} · {report['goal']}",
                          f"调用方：{report['target_module']} · {report['caller']}",
                          f"复用模块：{entry['module']}",
                          f"统一离线回归执行 {tests['executed']} 项，通过 {tests['passed']} 项，"
                          f"失败 {tests['failed']} 项，跳过 {tests['skipped']} 项。",
                          f"未验收范围：{limits}", f"候选标识：{report['change_id']}",
                          f"测试证据号：{report['evidence_id']}"])
    elif batch := response.get("android_batch"):
        lines.append(f"多任务第 {batch['attempt']} 次启动，模块 {batch['module']}")
        if phase == "batch_passed":
            tests = report["tests"]
            lines.extend([f"离线任务 {len(report['tasks'])} 项，验收范围仅限本次规则。",
                          f"统一 Kotlin/JVM 回归执行 {tests['executed']} 项，通过 {tests['passed']} 项，"
                          f"失败 {tests['failed']} 项，跳过 {tests['skipped']} 项。",
                          f"候选标识：{report['change_id']}", f"测试证据号：{report['evidence_id']}"])
        for task in report.get("tasks", []):
            lines.append(f"{task['id']}（{'、'.join(task['acceptance_ids'])}）{task['goal']}")
        for category, label in (("offline","本批离线规则"), ("covered","既有范围或持续约束"),
                                ("protocol","依赖后端协议"), ("integration","待集成验证"),
                                ("decision","待业务裁决")):
            ids = [c["id"] for c in report.get("coverage", []) if c["category"] == category]
            if ids:
                lines.append(f"{label} · {'、'.join(ids)}")
    elif part := response.get("android_slice"):
        if code in (None, UNKNOWN) and part.get("draft_file"):
            code = part["draft_file"]
        lines.append(f"子任务第 {part['attempt']} 次启动，模块 {part['module']}" +
                     (f"，聚焦 {part['focus_id']}" if part.get("focus_id") else ""))
        if route := part.get("test_route"):
            lines.append(f"测试方式：{ {'gradle':'项目原生 Gradle', 'offline-jvm':'离线 Kotlin/JVM'}.get(route['kind'], route['kind'])} · {route['reason']}")
            if route.get("task"):
                lines.append("单测任务：" + route["task"])
            if part.get("changes"):
                lines.append("草稿文件：" + "、".join(row["path"] for row in part["changes"]))
            if report.get("validation_scope"):
                lines.append("局部验收范围：" + report["validation_scope"])
            if report.get("limits"):
                lines.append("验收边界：" + report["limits"])
            labels = {"history":"历史", "baseline":"原版", "candidate":"候选", "control":"错误对照"}
            for name, counts in report.get("phase_results", {}).items():
                lines.append(f"{labels[name]} JUnit：执行 {counts['executed']} 项，失败 {counts['failures']} 项，跳过 {counts['skipped']} 项。")
            if part["attempt"] > 1:
                lines.append("已保留前轮产物，本轮从原工单续办。")
            if report.get("failure_kind") and report.get("reason"):
                lines.append(f"受阻环节 {report.get('failed_stage', '未知')} · {report['failure_kind']} · {report['reason']}")
        if phase == "native_draft_passed":
            tests = report["tests"]
            lines.extend([f"候选 JUnit 执行 {tests['executed']} 项，失败 {tests['failures']} 项，跳过 {tests['skipped']} 项。",
                          f"候选标识：{report['change_id']}", f"测试证据号：{report['evidence_id']}",
                          "终审：" + report["reason"]])
        if phase == "slice_passed" and report.get("iteration"):
            lines.append(f"第 {report['iteration']} 轮通过，自动返工 {report['iteration']-1} 次。")
        if phase == "slice_passed":
            tests = report["tests"]
            lines.extend([f"范围：{report['scope']}", f"候选标识：{report['change_id']}",
                          f"测试证据号：{report['evidence_id']}",
                          f"离线 Kotlin/JVM 测试：执行 {tests['executed']} 项，通过 {tests['passed']} 项，"
                          f"失败 {tests['failed']} 项，跳过 {tests['skipped']} 项。"])
    if response.get("automatic") and not scope and not confirmation and phase in ("blocked", "needs_changes", "adapter_needed", "failed"):
        lines.append(" ".join(str(report.get("reason") or response.get("error") or "请核对执行环境。").split())[:400])
    if repair := response.get("copy_repair"):
        if repair["code"] == "business":
            lines.append("V1 已写回副本，常规单测和严格编译通过，独立业务用例失败。")
        else:
            lines.append(f"V1 已写回副本，类型检查失败（{repair['file']} {repair['code']}）。")
        if state == "running":
            lines.append("原工单正在核对原因并按证据返工，未授权写回 V2。")
        elif repair.get("typecheck") == "passed":
            lines.append("测试岗归因：" + repair["diagnosis"])
            lines.append("V2 保留原测试，严格编译和独立终审通过。")
            if repair.get("business") == "passed":
                lines.append("V2 已在送审前通过首版失败的同一业务用例。")
        else:
            lines.append("V2 尚无可用批准，已停止自动返工。")
    if diagnosis := response.get("copy_diagnosis"):
        label = {"test":"测试预期不符", "environment":"运行配置影响结果"}.get(
            diagnosis.get("classification"), "证据不足")
        lines.append(f"副本诊断为{label}，未自动修改代码或测试。{diagnosis['reason']}")
    if confirmation:
        label = "自动核验计划" if automatic else "已确认预览"
        lines.append(f"{label}：{confirmation['preview_id']}")
        if phase in ("confirmed_preview_passed", "written_back"):
            plan = delivery["confirmed_plan"]
            counts = plan["counts"]
            if units := plan.get("work_items"):
                lines.append(f"拆分 {len(units)} 项业务变更，共用一个函数，合并验收。")
                for item in units:
                    lines.append(f'  {item["acceptance"]} {item["source"]} → 「{item["expected"]}」'
                                 f' · {" → ".join(item["covered_by"])}')
                if plan.get("review_rework"):
                    lines.append("首审退回后原单返工 1 次，冻结测试复跑并重新终审。")
            before = delivery["actual_tests"]["baseline"]
            if guard := plan.get("compatibility"):
                case = guard["case"]
                action = "补建" if guard["action"] == "add" else "保留"
                lines.append(f'兼容保护（{action}）{case["function"]} 旧版与终审版均实测「{case["expected"]}」。')
                if guard["repaired"]:
                    lines.append(f'写回前拦截首版「{guard["initial"]}」，原单返工 1 次，复测同一用例通过。')
            lines.extend((f"实际更新 {counts['update']} 条，补建 {counts['add']} 条，保留 {counts['keep']} 条断言",
                          f"旧源码配新测试：{before['executed']} 项中 {before['failures']} 项失败",
                          f"逐条断言 {plan['assertions']} 项、可达输入对照 {plan['combinations']} 项均通过（另计）"))
        elif result in ("blocked", "needs_changes") and report.get("reason"):
            lines.append(report["reason"])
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
        if trace := delivery.get("call_trace"):
            if added := delivery["actual_tests"].get("additions"):
                lines.append(f"关联验收项的新增 Vitest 用例 {added['candidate_passed']} 项，关联 {added['acceptance_count']} 条验收项，"
                             f"基线失败 {added['baseline_failed']} 项，候选通过 {added['candidate_passed']} 项。"
                             "已登记的原有测试入口文件未修改。")
            if trace["state"] == "resolved":
                lines.append("基线调用链（静态分析） " + " → ".join(trace["functions"]))
            else:
                lines.append("基线调用链未能确认。")
    if code or (not confirmation and state != "running"):
        lines.append(f"代码保存位置：{code or UNKNOWN}")
    if state != "running" or writeback != UNKNOWN:
        lines.append(f"原工作区写回：{writeback}")
    if state != "running" and not scope and not confirmation and (not subject or subject["kind"] != "patch_snapshot"):
        lines.extend((f"候选提交：{candidate or ('无' if phase == BASELINE_DONE else UNKNOWN)}",
                      f"终审提交：{review_commit or ('无' if phase == BASELINE_DONE else UNKNOWN)}"))
    if copy:
        lines.append(f"仅限已登记副本：{target}")
        if phase == "confirmed_preview_passed":
            lines.append("发送「查看实际改动和测试结果」预览副本写回。")
        elif phase == "written_back":
            regression = response.get("copy_regression", {})
            lines.extend(copy_regression_lines(regression))
            if regression.get("status") != "passed":
                phase = "copy_regression_failed"
                lines[0] = "副本已写入，回归未通过或未完成"
    elif scope:
        lines.append("本轮只读原基线，未授权写回。")
    elif confirmation or state != "running":
        lines.append("自动模式不会写回。" if automatic else
                     "本次确认不授权写回。" if confirmation else f"写回目标：{target or UNKNOWN}")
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
