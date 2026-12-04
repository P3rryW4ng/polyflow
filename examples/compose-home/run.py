"""Run one neutral request on a Compose home and optionally compare existing XML-home evidence."""
import argparse
import os
from pathlib import Path
import re
import sys


HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "mixed-tabs"))
import compare as demo

MODEL = "gpt-6.2-astra"
ARM = "after"
NAME = "compose-home"


def launch(root, cache, resume):
    if resume:
        experiment = demo.read(root / "experiment.json")
        if (experiment["example"] != NAME or experiment["model"] != MODEL
                or experiment["request"] != demo.REQUEST or experiment["base"] != demo.base_of(root / "project")):
            raise ValueError("已登记的实验、模型、需求或业务基线与本例不符。")
        if cache and demo.read(root / ARM / "config.json").get("readonly_modules_cache") != str(cache):
            raise ValueError("恢复时须沿用原实验的依赖缓存。")
    else:
        experiment = demo.prepare(root, MODEL, cache, source_project=HERE / "project", example=NAME, arms=(ARM,))
    if ARM not in experiment["jobs"]:
        if resume:
            # Recover a completed dispatch if the client stopped before recording its ID.
            expected = {"title": demo.REQUEST, "files": [], "config": demo.read(root / ARM / "config.json")}
            matches = [p.parent.name for p in (root / ARM / "jobs").glob("*/request.json") if demo.read(p) == expected]
            if len(matches) != 1:
                raise ValueError("此输出目录没有唯一可恢复的已派作业。首次派单请使用新的输出目录。")
            job_id = matches[0]
        else:
            job = demo.call(root / ARM, "start_job", {"title": demo.REQUEST, "request_id": "compose-home-tab"})
            job_id = job["run_id"]
        experiment["jobs"][ARM] = job_id
        demo.save(root / "experiment.json", experiment)
    print("任务 " + experiment["jobs"][ARM], flush=True)
    return experiment


def receive(root, experiment):
    while True:
        result = demo.call(root / ARM, "status", {"run_id": experiment["jobs"][ARM], "wait_seconds": 10})
        if result["state"] != "running":
            return demo.collect(root, ARM, result)


def launcher_stack(repo, revision, path):
    if path:
        source = demo.git(repo, "show", revision + ":" + path, check=False).stdout.decode()
        if re.search(r"\bsetContentView\s*\(\s*R\.layout\.", source):
            return "Android Views / XML"
        if "androidx.activity.compose.setContent" in source and re.search(r"\bsetContent\s*\{", source):
            return "Jetpack Compose"
    return "未定位"


def characterize(root, experiment, row):
    """Identify the baseline launcher from its code, then check what the developer actually received."""
    ctx = row.get("developer_context", {})
    base = experiment["base"]
    repo = root / "project"
    batches, exact = demo.verified_deliveries(repo, base, row)
    entry = ctx.get("entry")
    stack = launcher_stack(repo, base, entry)
    checks = {
        "only_original_request": row["title_only"],
        "frozen_base": base == row["base"] == demo.base_of(repo),
        "entry_routed": ctx.get("mode") == "entry" and entry in ctx.get("production_files", []),
        "source_footprint_verified": exact,
        "public_developer_decision": bool(ctx.get("decision", "").strip()),
        "four_isolated_roles": {r["role"] for r in row["receipts"]} == set(demo.ROLES)
                               and all(r["backend"] == "codex" and r["model"] == MODEL
                                       and r["environment_access"] is False and r["reachable_mcp_services"] == 0
                                       for r in row["receipts"])
                               and len({r["thread_id"] for r in row["receipts"]}) == len(row["receipts"]),
        "bound_gradle_and_initial_review": row.get("gradle_verified") is True and row.get("initial_review_verified") is True,
    }
    row["launcher_stack"] = stack
    row["candidate_launcher_stack"] = "未定位"
    if checks["bound_gradle_and_initial_review"] and ctx.get("manifest"):
        from device_check import candidate
        with candidate(root, ARM) as (checkout, identity):
            manifest = ctx["manifest"]
            if demo.git(checkout, "diff", "--quiet", base, identity["tree"], "--", manifest, check=False).returncode == 0:
                row["candidate_launcher_stack"] = launcher_stack(checkout, identity["tree"], entry)
    checks["candidate_keeps_launcher_stack"] = stack != "未定位" and row["candidate_launcher_stack"] == stack
    row["source_calls"] = len(batches)
    row["sent_source_bytes"] = sum(batch["production_bytes"] for batch in batches)
    return checks


def history(previous):
    experiment = demo.read(previous / "experiment.json")
    if (experiment.get("example") != "mixed-tabs" or experiment.get("model") != MODEL
            or experiment.get("request") != demo.REQUEST):
        raise ValueError("所选旧目录与示例、原话或模型不符。")
    job = experiment["jobs"][ARM]
    directory = previous / ARM / "jobs" / job
    result = demo.read(directory / "status.json")
    if (result.get("state") != "finished" or result.get("run_id") != job
            or result.get("result") != demo.read(directory / "artifacts/report.json")):
        raise ValueError("旧 MCP 返回值与该作业的原始报告不符。")
    row = demo.collect(previous, ARM, result)
    checks = characterize(previous, experiment, row)
    demo.device_review(previous, ARM, row, None, existing_only=True)
    if not all(checks.values()) or not row["device_review"]["verified"]:
        raise ValueError("旧作业的文件投递、真实岗位、同一补丁的测试或评审记录不完整。")
    return row


def verdict(row):
    if not row.get("initial_review_verified"):
        return "证据待核对"
    if row.get("device_review", {}).get("verified") is True:
        return "复审通过" if row["final_review_passed"] else "复审退回"
    return "初审通过" if row["final_review_passed"] else "初审退回"


def describe(label, row, folder):
    ctx = row.get("developer_context", {})
    artifacts = folder / row["artifacts"]
    lines = [f"## {label}", "", f"作业 `{row['job']}`，基线入口采用 {row['launcher_stack']}。"
             f"在同一基线上实际应用补丁后，重新核对清单和入口代码得到 {row['candidate_launcher_stack']}。", ""]
    if ctx.get("edges"):
        lines.append("Polyflow 根据以下文件引用定位入口。")
        lines.append("")
        lines.extend(f"- `{edge['from']}` → `{edge['to']}`" for edge in ctx["edges"])
        lines.append("")
    for number, call in enumerate(row["developer_file_inputs"], 1):
        files = call["production"]
        lines.extend([f"第 {number} 次投递给开发者的生产源码正文共 {len(files)} 个文件、{sum(files.values())} 字节。", ""])
        lines.extend(f"- `{name}` · {size} 字节" for name, size in sorted(files.items()))
        public = sorted(set(call["public_context"]) | set(call["project_standards"]))
        lines.extend(["", "同时投递的公共资料为 " + "、".join(f"`{p}`" for p in public) + "。", ""])
    if ctx.get("name_only_files"):
        lines.extend(["以下文件曾出现在可补读的路径清单中。是否收过正文可查上面每次实际投递的文件。", "",
                      *[f"- `{p}`" for p in ctx["name_only_files"]], ""])
    if ctx.get("decision"):
        lines.extend(["开发 Agent 给出的选择和依据", "", *["> " + line for line in ctx["decision"].splitlines()], ""])
    lines.extend(["实际补丁包含的文件", "", *[f"- 生产代码 `{p}`" for p in row["changed_sources"]],
                  *[f"- 测试代码 `{p}`" for p in row["changed_tests"]], ""])
    for task in row.get("tests", []):
        for phase, label_phase in (("baseline", "原代码加本次测试"), ("candidate", "候选代码加同一组测试")):
            run = task.get(phase)
            if run:
                lines.append(f"- {label_phase}运行 `{task['task']}`，共 {run['executed']} 个测试，"
                             f"{run['failures']} 个失败，{run['skipped']} 个跳过。")
    lines.extend(["", f"MCP 原始状态 `{row['status']}`。{row.get('review', {}).get('reason') or row.get('reason') or ''}", "",
                  f"最终记录为**{verdict(row)}**。"])
    if row.get("device_review"):
        device = row["device"]
        devdir = folder / "device" / ARM
        lines.extend(["", f"在 Android API {device['sdk']} 上核对了 {len(device['scenes'])} 个设备场景，栏目顺序为 " + " → ".join(device["tab_order"])
                      + f"，点击收藏后内容标题为「{device['favorites_heading']}」。", "",
                      row["device_review"]["review"]["reason"], "",
                      f"[设备回执]({devdir}/device.json) · [收藏页截图]({devdir}/02-favorites.png) · "
                      f"[补充评审]({devdir}/review-device.json)"])
        if device.get("tab_role"):
            lines.extend(["", f"候选源码 `{device['tab_role']['file']}` 提供 Compose `Role.Tab`。"
                          f"[实装 APK 与前台 Activity]({devdir}/runtime.json) · [设备断言回放]({devdir}/replay_assertions.py)"])
    lines.extend(["", f"基线 `{row.get('base')}`，补丁 SHA-256 `{row.get('patch_sha256', '尚无补丁')}`。", ""])
    if row.get("patch_sha256"):
        lines.extend([f"[完整补丁]({artifacts}/android/change.patch) · [Gradle 测试]({artifacts}/android/gradle-evidence.json) · "
                      f"[初审意见]({artifacts}/review.json)", ""])
    return lines


def write_result(root, row, checks, previous=None, old=None):
    report = {"request": demo.REQUEST, "model": MODEL, "current": row, "checks": checks}
    lines = ["# 同一句需求在双栈 Android 首页的实际开发记录", "",
             f"主窗口发送「{demo.REQUEST}」。四个岗位各用独立会话，模型均为 `{MODEL}`。", ""]
    if old:
        report["previous"] = old
        report["same_contract"] = old.get("contract") == row.get("contract")
        lines += ["| 项目 | 候选启动入口 | 实际投递生产源码（去重文件数 / 累计字节） | 最终评审 |",
                  "| --- | --- | --- | --- |"]
        for label, item in (("本次工程", row), ("旧工程（上次的入口模式）", old)):
            count = len(item.get("developer_context", {}).get("production_files", []))
            lines.append(f"| {label} | {item['candidate_launcher_stack']} | {count} / {item['sent_source_bytes']} | {verdict(item)} |")
        lines.extend(["", "两次协调者的验收规格" + ("相同。" if report["same_contract"] else "有差异，原文可在 comparison.json 对照。")
                      + "模型独立运行，两次结果只描述这两个项目。", ""])
    lines.extend(describe("本次工程", row, Path(".")))
    if old:
        lines.extend(describe("旧工程的入口模式（复核上次证据）", old, Path(os.path.relpath(previous, root))))
    lines.extend(["## 核验结果", "", *[f"- {'通过' if ok else '未通过'} · `{name}`" for name, ok in checks.items()]])
    demo.save(root / "comparison.json", report)
    (root / "walkthrough.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return all(checks.values())


def summarize(root, experiment, row, cache, device, previous):
    checks = characterize(root, experiment, row)
    checks["compose_launcher"] = row["launcher_stack"] == "Jetpack Compose"
    saved = (root / "device" / ARM / "review-device.json").is_file()
    if (device or saved) and not experiment.get("device_review_required"):
        experiment["device_review_required"] = True
        demo.save(root / "experiment.json", experiment)
    required = experiment.get("device_review_required", False)
    checks["current_approved"] = row.get("final_review_passed") is True and not required
    passed = write_result(root, row, checks)
    if (device or saved) and checks["bound_gradle_and_initial_review"]:
        demo.device_review(root, ARM, row, cache, existing_only=saved)
        checks["current_approved"] = row["final_review_passed"] and row["device_review"]["verified"] is True
        passed = write_result(root, row, checks)
    if previous is None:
        return passed
    old = history(previous)
    checks["previous_xml_launcher"] = old["launcher_stack"] == "Android Views / XML"
    checks["same_standards"] = old.get("standards_sha256") == row.get("standards_sha256")
    shared_docs = set(old["developer_context"].get("public_files", []))
    checks["same_public_project_docs"] = (bool(shared_docs) and shared_docs == set(row.get("developer_context", {}).get("public_files", []))
        and all(demo.git(previous / "project", "show", old["base"] + ":" + path).stdout
                == demo.git(root / "project", "show", experiment["base"] + ":" + path).stdout for path in shared_docs))
    return write_result(root, row, checks, previous, old)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path, help="示例外的全新目录，或要恢复的旧目录")
    parser.add_argument("--modules-cache", type=Path, help="可选的 Gradle modules-2 离线缓存")
    parser.add_argument("--dispatch-only", action="store_true", help="派单并返回编号，稍后用 --resume 等待")
    parser.add_argument("--resume", action="store_true", help="接回同一作业，复核已完成的证据")
    parser.add_argument("--device", action="store_true", help="在专用模拟器验证同一份候选补丁并补充评审")
    parser.add_argument("--previous", type=Path, help="已有的 XML 首页 mixed-tabs 输出目录，用于事后对照")
    args = parser.parse_args()
    root = args.output.expanduser().resolve()
    cache = args.modules_cache.expanduser().resolve(strict=True) if args.modules_cache else None
    if cache and (cache.name != "modules-2" or not cache.is_dir()):
        parser.error("依赖缓存须为已存在的 modules-2 目录。")
    experiment = launch(root, cache, args.resume)
    if args.dispatch_only:
        return
    row = receive(root, experiment)
    previous = args.previous.expanduser().resolve() if args.previous else None
    passed = summarize(root, experiment, row, cache, args.device, previous)
    print(root / "walkthrough.md", flush=True)
    if not passed:
        sys.exit("本次候选或实验验证仍有未通过的项目，见 walkthrough.md。")


if __name__ == "__main__":
    main()
