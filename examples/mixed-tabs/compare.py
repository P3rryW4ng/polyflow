"""Compare the full-module and entry-focused inputs using the local Polyflow MCP server."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

EXAMPLE = Path(__file__).resolve().parent
TOOLKIT = EXAMPLE.parents[1]
sys.path.insert(0, str(TOOLKIT))
from common import ROLES, base_of, canonical, git, read, save, sha
from workflow import check_review

REQUEST = "新增收藏 Tab"
ARMS = ("before", "after")


def call(state, tool, arguments):
    """Use the same stdio tools as the main Codex window, including detached job execution."""
    init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "polyflow-example", "version": "1"}}}
    messages = [init, {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                 "params": {"name": tool, "arguments": arguments}}]
    raw = subprocess.check_output(
        [sys.executable, "-B", "-I", str(TOOLKIT / "server.py")],
        input="".join(json.dumps(m, ensure_ascii=False) + "\n" for m in messages),
        env={**os.environ, "POLYFLOW_STATE": str(state)}, text=True, timeout=90)
    responses = [json.loads(line) for line in raw.splitlines()]
    reply = next(item for item in responses if item["id"] == 2)
    if "error" in reply:
        raise RuntimeError(reply["error"]["message"])
    result = reply["result"]
    body = result["content"][0]["text"]
    if result.get("isError"):
        raise RuntimeError(body)
    return json.loads(body)


def prepare(root, model, modules_cache, *, source_project=EXAMPLE / "project", example="mixed-tabs", arms=ARMS):
    if root.is_relative_to(source_project):
        raise ValueError("请在示例业务项目之外创建新的输出目录。")
    root.mkdir(parents=True, exist_ok=False)
    repo = root / "project"
    shutil.copytree(source_project, repo, ignore=shutil.ignore_patterns(
        ".git", ".gradle", ".kotlin", ".idea", "build", "local.properties"))
    git(repo, "init", "--template=", "-q", "-b", "main")
    git(repo, "add", ".")
    git(repo, "-c", "user.name=Polyflow Demo", "-c", "user.email=demo@example.invalid",
        "commit", "-qm", "Mixed UI project baseline")
    experiment = {"example": example, "request": REQUEST, "base": base_of(repo), "model": model, "jobs": {}}
    for arm in arms:
        config = {"workspace": str(repo), "input_root": str(repo),
                  "roles": {role: {"backend": "codex", "model": model} for role in ROLES},
                  "require_red": True, "developer_explain": True}
        if arm == "before":
            config["developer_context_mode"] = "full"
        if modules_cache:
            config["readonly_modules_cache"] = str(modules_cache)
        config["gradle_version"] = "8.13"
        save(root / arm / "config.json", config)
    save(root / "experiment.json", experiment)
    return experiment


def collect(root, arm, response):
    run_id = response["run_id"]
    directory = root / arm / "jobs" / run_id / "artifacts"
    report = response.get("result", {})
    row = {"job": run_id, "artifacts": str(directory.relative_to(root)),
           "status": report.get("status", response["state"]), "base": report.get("base_commit"),
           "reason": report.get("reason") or response.get("error"), "questions": report.get("questions", []),
           "failed_stage": report.get("failed_stage"),
           "changed_sources": report.get("changed_sources", []), "changed_tests": report.get("changed_tests", []),
           "receipts": [c["receipt"] for c in report.get("model_calls", []) if c.get("receipt")],
           "developer_file_inputs": [c["file_inputs"] for c in report.get("model_calls", [])
                                     if c["role"] == "developer" and c.get("file_inputs") and c.get("receipt")]}
    request = read(directory.parent / "request.json")
    row["title_only"] = request.get("title") == REQUEST and not request.get("files") and "subtasks" not in request
    if (directory / "contract.json").exists():
        row["contract"] = read(directory / "contract.json")
    if (directory / "standards.json").exists():
        standards = read(directory / "standards.json")
        row["project_rules"] = sorted(standards["project"])
        row["standards_sha256"] = sha(canonical(standards))
    if (directory / "android/report.json").exists():
        android = read(directory / "android/report.json")
        row["developer_context"] = android.get("developer_context", {})
        row["changed_sources"] = android.get("changed_production", row["changed_sources"])
        row["changed_tests"] = android.get("changed_tests", row["changed_tests"])
    if (directory / "review.json").exists():
        row["review"] = read(directory / "review.json")
    if (directory / "android/gradle-evidence.json").exists():
        evidence = read(directory / "android/gradle-evidence.json")
        row["tests"] = []
        for task in evidence["tasks"]:
            result = {"task": task["task"]}
            for phase in ("baseline", "candidate"):
                if phase in task:
                    result[phase] = {k: task[phase][k] for k in ("status", "executed", "failures", "skipped", "cases")}
            row["tests"].append(result)
    if "review" in row and "tests" in row and (directory / "android/change.patch").is_file():
        patch = (directory / "android/change.patch").read_bytes()
        review = row["review"]
        row["patch_sha256"] = sha(patch)
        row["change_id"] = sha(canonical({"base_commit": row["base"], "patch_sha256": row["patch_sha256"]}))
        row["gradle_verified"] = (
            row["patch_sha256"] == android["patch_sha256"]
            and row["change_id"] == report["change_id"] == review["change_id"] == evidence["change_id"]
            and review["evidence_id"] == sha(canonical(evidence)) == report["evidence_id"] == android["evidence_id"]
            and evidence["base_commit"] == row["base"] and evidence["checks"]["passed"] is True)
        initial_pass = check_review(review, row["contract"], row["change_id"], report["evidence_id"])
        row["initial_review_verified"] = (row["gradle_verified"] and android["status"] == row["status"]
                                           and row["status"] in ("passed", "needs_changes")
                                           and initial_pass == (row["status"] == "passed"))
        row["final_review_passed"] = initial_pass and row["initial_review_verified"]
    return row


def device_review(root, arm, row, modules_cache, existing_only):
    from device_check import load_evidence, verify_candidate
    from review_device import run as review_with_device
    if not row.get("gradle_verified") or (row["status"] != "passed" and row["failed_stage"] != "reviewer"):
        raise ValueError(f"{arm} 缺少版本一致的候选补丁、通过的 Gradle 证据或初审。")
    device = load_evidence(root, arm) if existing_only else verify_candidate(root, arm, modules_cache)
    if (device["patch_sha256"] != row["patch_sha256"] or device["change_id"] != row["change_id"]
            or device["job"] != row["job"] or device["base"] != row["base"]):
        raise ValueError(f"{arm} 的设备证据与本次作业或补丁不符。")
    followup = review_with_device(root, arm, existing_only=existing_only)
    row["device"] = {k: device[k] for k in ("sdk", "apk_sha256", "tree", "tab_order", "favorites_heading",
                                            "tab_role", "runtime_sha256", "assertion_suite_sha256") if k in device}
    row["device"]["scenes"] = [capture["scene"] for capture in device["captures"]]
    row["device_review"] = followup
    row["final_review_passed"] = (followup["verified"] is True and followup["approved"] is True
                                  and followup["change_id"] == row["change_id"])


def verified_deliveries(repo, base, row):
    calls = row["developer_file_inputs"]
    sizes = {}
    exact = bool(calls)
    batches = []
    for call in calls:
        production = call["production"]
        batches.append({"production_files": sorted(production), "production_bytes": sum(production.values())})
        for group in ("production", "public_context", "project_standards"):
            for path, size in call[group].items():
                if path not in sizes:
                    sizes[path] = len(git(repo, "show", base + ":" + path).stdout)
                exact = exact and sizes[path] == size
    ctx = row.get("developer_context", {})
    sent_names = {path for batch in batches for path in batch["production_files"]}
    exact = exact and sent_names == set(ctx.get("production_files", [])) and batches == ctx.get("deliveries")
    return batches, exact


def verify(root, experiment, rows):
    if any(not row.get("gradle_verified") for row in rows.values()):
        return {"both_gradle_runs_verified": False}
    base = experiment["base"]
    before, after = (rows[a]["developer_context"] for a in ARMS)
    contexts = [before, after]
    receipts = [r for arm in ARMS for r in rows[arm]["receipts"]]
    sent = {}
    exact = True
    for arm in ARMS:
        batches, verified = verified_deliveries(root / "project", base, rows[arm])
        sent[arm] = sum(batch["production_bytes"] for batch in batches)
        exact = exact and verified
    return {
        "only_original_request": all(row["title_only"] for row in rows.values()),
        "same_base": all(row["base"] == base for row in rows.values()),
        "same_standards": rows["before"]["standards_sha256"] == rows["after"]["standards_sha256"],
        "all_roles_live": all({r["role"] for r in row["receipts"]} == set(ROLES) for row in rows.values())
                          and all(r["backend"] == "codex" and r["model"] == experiment["model"]
                                  and r["environment_access"] is False for r in receipts)
                          and len({r["thread_id"] for r in receipts}) == len(receipts),
        "both_gradle_runs_verified": all(row["gradle_verified"] for row in rows.values()),
        "routed_from_full_to_entry": before["mode"] == "full" and after["mode"] == "entry"
                                     and after["entry"] in after["production_files"],
        "fewer_source_files": set(after["production_files"]) < set(before["production_files"]),
        "fewer_source_bytes_including_repeat_calls": 0 < sent["after"] < sent["before"],
        "file_inputs_match_git": exact,
        "developer_decisions": all(context.get("decision", "").strip() for context in contexts),
    }


def walkthrough(root, comparison):
    lines = ["# 新增收藏 Tab：开发上下文对照", "", f"同一业务基线 `{comparison['base']}`，"
             f"四个岗位均配置为 `{comparison['model']}`。", "",
             "| 对照组 | MCP 初审状态 | 最终评审 |", "| --- | --- | --- |"]
    labels = {"approved": "通过", "needs_changes": "退回", "pending": "证据待核对"}
    for arm, heading in (("before", "改进前"), ("after", "改进后")):
        outcome = comparison["outcomes"][arm]
        lines.append(f"| {heading} | `{outcome['initial']}` | {labels[outcome['final']]} |")
    lines.append("")
    for arm, heading in (("before", "改进前"), ("after", "改进后")):
        row = comparison["arms"][arm]
        folder = row["artifacts"]
        lines.extend([f"## {heading}", "", f"MCP 作业 `{row['job']}`，原始状态 `{row['status']}`。", ""])
        for number, delivered in enumerate(row["developer_file_inputs"], 1):
            sources = delivered["production"]
            lines.append(f"开发者第 {number} 次收到 {len(sources)} 个生产文件的正文，共 {sum(sources.values())} UTF-8 字节。")
            lines.append("")
            lines.extend(f"- `{path}` · {size} 字节" for path, size in sorted(sources.items()))
            lines.append("")
            public_paths = sorted(set(delivered["public_context"]) | set(delivered["project_standards"]))
            if public_paths:
                lines.extend(["同时收到的项目公共资料：" + "、".join(f"`{path}`" for path in public_paths) + "。", ""])
        context = row.get("developer_context", {})
        if context.get("entry"):
            lines.extend([f"定位入口：`{context['entry']}`。{context['reason']}", ""])
        if context.get("name_only_files"):
            names = "、".join(f"`{path}`" for path in context["name_only_files"])
            lines.extend([f"另有 {names} 出现在可补读清单中，本次只投递了文件名。", ""])
        if context.get("decision"):
            lines.extend(["开发 Agent 给出的选型依据：", "", *["> " + line for line in context["decision"].splitlines()], ""])
        if row["changed_sources"]:
            lines.extend(["实际修改：" + "、".join(f"`{p}`" for p in row["changed_sources"]) + "。", ""])
        for task in row.get("tests", []):
            if "candidate" in task:
                result = task["candidate"]
                lines.append(f"- `{task['task']}` · {result['status']}，执行 {result['executed']}，"
                             f"失败 {result['failures']}，跳过 {result['skipped']}。")
        review = row.get("review", {})
        if review:
            lines.extend(["", f"初审意见：{review['reason']}", "",
                          f"[Gradle 证据]({folder}/android/gradle-evidence.json) · "
                          f"[原始评审]({folder}/review.json) · [实际业务差异]({folder}/android/change.patch)", ""])
        elif row.get("reason") or row.get("questions"):
            lines.extend(["", row.get("reason") or "；".join(row["questions"]), ""])
        followup = row.get("device_review")
        if followup:
            device = row["device"]
            final = "通过" if row["final_review_passed"] else "退回"
            lines.extend([f"针对同一补丁的设备复审结果为**{final}**。{followup['review']['reason']}", "",
                          f"安装候选 APK `{device['apk_sha256'][:12]}`，实测 Tab 顺序为 "
                          + " → ".join(device["tab_order"]) + "。",
                          f"[设备证据](device/{arm}/device.json) · [收藏页截图](device/{arm}/02-favorites.png) · "
                          f"[真实复审回执](device/{arm}/review-device.json)", ""])
    lines += ["四个岗位在每组作业中独立运行。两次协调者的结构化规格"
              + ("完全相同。" if comparison["identical_contracts"] else "有差异，原文可在 comparison.json 对照。")]
    (root / "walkthrough.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def review_outcomes(rows, device):
    outcomes = {}
    for arm in ARMS:
        row = rows[arm]
        followup = row.get("device_review", {})
        initial = row.get("initial_review_verified") is True
        complete = initial and (not device or followup.get("verified") is True)
        final = "pending"
        if complete:
            final = "approved" if row["final_review_passed"] else "needs_changes"
        outcomes[arm] = {"initial": row["status"], "final": final,
                         "evidence": "device_and_gradle" if device else "gradle"}
    outcomes["both_final_reviews_approved"] = all(outcomes[arm]["final"] == "approved" for arm in ARMS)
    return outcomes


def meets_release_checks(checks, outcomes, require_both):
    return all(checks.values()) and (not require_both or outcomes["both_final_reviews_approved"])


def write_comparison(root, experiment, rows, device, require_both):
    checks = verify(root, experiment, rows)
    outcomes = review_outcomes(rows, device)
    checks["both_review_outcomes_verified"] = all(outcomes[arm]["final"] != "pending" for arm in ARMS)
    checks["improved_version_approved"] = outcomes["after"]["final"] == "approved"
    comparison = {"request": REQUEST, "base": experiment["base"], "model": experiment["model"],
                  "arms": rows, "checks": checks, "outcomes": outcomes, "identical_contracts":
                      "contract" in rows["before"] and rows["before"]["contract"] == rows["after"].get("contract")}
    save(root / "comparison.json", comparison)
    walkthrough(root, comparison)
    return meets_release_checks(checks, outcomes, require_both)


def run(root, model, resume, modules_cache=None, device=False, require_both=False):
    if modules_cache:
        modules_cache = modules_cache.expanduser().resolve(strict=True)
        if modules_cache.name != "modules-2" or not modules_cache.is_dir():
            raise ValueError("离线依赖缓存须是 modules-2 目录。")
    if resume:
        experiment = read(root / "experiment.json")
        model = model or experiment["model"]
    else:
        if model is None:
            from server import default_roles
            catalog = call(root / "before", "list_models", {})
            model = default_roles({"codex": catalog["codex"]})["developer"]["model"]
        experiment = prepare(root, model, modules_cache)
    if (experiment.get("example") != "mixed-tabs" or experiment["request"] != REQUEST
            or experiment["base"] != base_of(root / "project") or experiment["model"] != model):
        raise ValueError("输出目录与本次示例、模型或项目基线不符。")
    if resume and modules_cache and any(
            read(root / arm / "config.json").get("readonly_modules_cache") != str(modules_cache) for arm in ARMS):
        raise ValueError("恢复对照时请沿用已登记的依赖缓存，或省略 --modules-cache。")
    jobs = experiment["jobs"]
    for arm in ARMS:
        if arm not in jobs:
            if resume:
                raise ValueError(f"{arm} 尚无已登记作业编号，无法只读恢复。")
            result = call(root / arm, "start_job", {"title": REQUEST, "request_id": "mixed-tabs-comparison"})
            jobs[arm] = result["run_id"]
            save(root / "experiment.json", experiment)
        print(arm, jobs[arm], flush=True)
    rows = {}
    while len(rows) != len(ARMS):
        for arm in ARMS:
            if arm in rows:
                continue
            result = call(root / arm, "status", {"run_id": jobs[arm], "wait_seconds": 10})
            if result["state"] != "running":
                rows[arm] = collect(root, arm, result)
                print(arm, rows[arm]["status"], flush=True)
    if device or any((root / "device" / arm / "review-device.json").is_file() for arm in ARMS):
        if not experiment.get("device_review_required"):
            experiment["device_review_required"] = True
            save(root / "experiment.json", experiment)
    device_required = experiment.get("device_review_required", False)
    passed = write_comparison(root, experiment, rows, device_required, require_both)
    for arm, row in rows.items():
        saved_review = (root / "device" / arm / "review-device.json").is_file()
        if device or (resume and saved_review):
            print(arm, "核对设备证据和复审回执", flush=True)
            device_review(root, arm, row, modules_cache, existing_only=saved_review or not device)
            passed = write_comparison(root, experiment, rows, device_required, require_both)
    print(root / "comparison.json", flush=True)
    return passed


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path, help="新的示例输出目录")
    parser.add_argument("--model", help="四个岗位使用的同一 Codex 模型，默认从隔离环境的实时目录选择")
    parser.add_argument("--modules-cache", type=Path, help="已备齐 Android 依赖的 Gradle modules-2 缓存目录")
    parser.add_argument("--device", action="store_true", help="在独立模拟器验证候选并向真实评审者补交设备证据")
    parser.add_argument("--require-both", action="store_true", help="严格模式要求两组最终评审都通过")
    parser.add_argument("--resume", action="store_true", help="从同一目录接回已派发的作业，重读测试及评审")
    args = parser.parse_args()
    if not run(args.output.expanduser().resolve(), args.model, args.resume, args.modules_cache,
               args.device, args.require_both):
        sys.exit("对照未全部通过，请检查 comparison.json 和各作业原始报告。")
