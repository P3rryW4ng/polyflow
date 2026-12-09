"""Demonstrate Polyflow's production batch worker using a fresh Android project."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import shutil
import sys
from unittest.mock import patch
import uuid

EXAMPLE = Path(__file__).resolve().parent
sys.path.insert(0, str(EXAMPLE.parents[1]))
from common import ROLES, git, read, save
from providers import call_role as live_role
import server

TITLE = "新增收藏 Tab。按两个子任务分别交付、测试和评审。"
LIST = ":app 收藏列表：按传入的数据顺序展示当前用户已收藏的标题；没有收藏时列表为空。"
NAV = ":app 首页导航：保留首页 Tab 和原内容，在其后追加收藏 Tab，点击后打开上一步的收藏列表。"
STEPS = [LIST, NAV]
JAVA = "app/src/main/java/example/favorites/"
TEST = "app/src/test/java/example/favorites/"
TASK = ":app:testDebugUnitTest"


def delivery(name, directory):
    return {"path": directory + name, "content": (EXAMPLE / "deliveries" / name).read_text()}


def cases(step):
    if step == LIST:
        return "FavoritesListTest", ["displaysSavedTitlesInSourceOrder", "emptyCollectionHasNoRows"]
    return "FavoritesNavigationTest", ["selectingFavoritesTabOpensTheSavedList"]


def role_player(review_model):
    def reply(backend, model, role, docs, schema):
        receipt = {"role": role, "source": "public scripted example"}
        if role == "coordinator":
            text = docs["requirement_sources"][0]["segments"][0]["text"]
            step = next(step for step in STEPS if step in text)
            return {"summary": step, "terms": [], "questions": [], "bindings": [], "acceptance": [
                {"id": "A1" if step == LIST else "B1", "verification_hint": step, "verification": "test",
                 "evidence": [{"ref": docs["requirement_sources"][0]["segments"][0]["id"], "quote": step}]}]}, receipt
        step = docs["contract"]["summary"]
        if role == "developer":
            name = "FavoritesList.java" if step == LIST else "HomePage.java"
            return {"files": [delivery(name, JAVA)]}, receipt
        test_class, methods = cases(step)
        if role == "tester":
            return {"files": [delivery(test_class + ".java", TEST)], "gradle_tasks": [TASK],
                    "expected_tests": [{"task": TASK, "class_name": "example.favorites." + test_class,
                                        "method_name": method, "acceptance_ids": [docs["contract"]["acceptance"][0]["id"]]}
                                       for method in methods]}, receipt

        commit = docs["commit"]
        print(f"Review {commit} ({'Codex ' + review_model if review_model else 'scripted replay'})", flush=True)
        if review_model:
            return live_role(backend, model, role, docs, schema)
        task = docs["gradle_evidence"]["tasks"][0]["candidate"]
        observed = {case["method_name"] for case in task["cases"] if case["status"] == "passed"}
        approved = (docs["parent_commit"] != commit and test_class + ".java" in docs["diff"]
                    and set(methods) <= observed and task["status"] == "passed")
        reason = f"{test_class} 的新增用例与该提交对应，Gradle 执行 {task['executed']} 项。"
        return {"commit": commit, "change_id": docs["change_id"], "evidence_id": docs["evidence_id"],
                "approved": approved, "standards_met": approved, "reason": reason, "test_brief": [],
                "maintenance_cost": {"status": "不适用", "explanation": "此脚本只核对 Gradle 用例。",
                                     "code_evidence": [], "observed": [], "inferred": []},
                "checks": [{"id": docs["contract"]["acceptance"][0]["id"], "passed": approved,
                            "reason": reason}]}, receipt
    return reply


def write_walkthrough(root, result):
    job = result["run_id"]
    batch = result["result"]
    artifacts = Path("state/jobs") / job / "artifacts"
    lines = ["# 新增收藏 Tab", "", f"任务 `{job}`，交付分支 `{batch['branch']}`。",
             "协调者、开发者和测试者使用示例中保存的响应。Git 提交和离线 Gradle 测试在本机实际执行。"]
    for index, step in enumerate(batch["steps"], 1):
        directory = artifacts / step["artifact_dir"]
        report = read(root / directory / "report.json")
        task = read(root / directory / "evidence.json")["tasks"][0]
        reviewer = next(call for call in report["model_calls"] if call["role"] == "reviewer")
        receipt = reviewer["receipt"]
        who = receipt.get("model", "示例回放")
        files = [*step["changed_sources"], *step["changed_tests"]]
        lines += ["", f"## {index}. {step['title']}", "",
                  f"父提交 `{step['parent_commit']}` → 通过测试后提交 `{step['commit']}`。",
                  f"改动文件 {', '.join(f'`{name}`' for name in files)}。", "",
                  f"在父提交上运行新增测试后，{task['baseline']['executed']} 项中有 "
                  f"{task['baseline']['failures']} 项失败。应用实现后，{task['candidate']['executed']} 项全部通过。"
                  f" [Gradle 证据]({directory}/evidence.json)", "",
                  f"评审者 `{who}` 签回 `{step['review']['commit']}`。{step['review']['reason']}"
                  f" [评审原文]({directory}/review.json) · [实际改动]({directory}/change.patch)"]
    regression = batch["final_regression"]
    lines += ["", "## 整体回归", "",
              f"从最终提交 `{regression['commit']}` 创建全新快照并执行 `{TASK}`，"
              f"共通过 {regression['executed']} 项。 [结果与原始报告索引]({artifacts}/regression/summary.json)", ""]
    lines += [f"- `{case['class_name']}.{case['method_name']}`" for case in regression["cases"]]
    lines += ["", "在本目录查看两次提交的完整差异：", "", "```sh"]
    lines.extend(f"git -C project show {step['commit']}" for step in batch["steps"])
    lines.extend(["```", ""])
    (root / "walkthrough.md").write_text("\n".join(lines), encoding="utf-8")


def prepare_project(root, list_ready=False):
    repo = root / "project"
    shutil.copytree(EXAMPLE / "project", repo)
    if list_ready:
        for name, directory in (("FavoritesList.java", JAVA), ("FavoritesListTest.java", TEST)):
            shutil.copyfile(EXAMPLE / "deliveries" / name, repo / directory / name)
    git(repo, "init", "--template=", "-q", "-b", "main")
    git(repo, "add", ".")
    git(repo, "-c", "user.name=Polyflow Demo", "-c", "user.email=demo@example.invalid",
        "commit", "-qm", "Android 首页基线")
    return repo


def run_job(root, repo, title, steps, review_model, reply):
    state = root / "state"
    roles = {role: {"backend": "example", "model": "recorded-" + role} for role in ROLES}
    if review_model:
        roles["reviewer"] = {"backend": "codex", "model": review_model}
    config = dict(workspace=str(repo), input_root=str(repo), roles=roles, require_red=True)
    run_id = str(uuid.uuid4())
    job = state / "jobs" / run_id
    save(state / "config.json", config)
    save(job / "request.json", {"title": title, "files": [], "subtasks": steps, "config": config})
    save(job / "status.json", {"run_id": run_id, "state": "running"})
    print(f"Task {run_id}\nRepository {repo}", flush=True)
    # The example supplies authored role replies in-process. The same worker,
    # artifact checks, Git operations and Gradle runner serve normal MCP jobs.
    with patch.dict(os.environ, POLYFLOW_STATE=str(state)), \
            patch("providers.call_role", side_effect=reply), \
            (job / "active.lock").open("a") as active:
        fcntl.flock(active, fcntl.LOCK_EX)
        server.work(run_id)
        return server.status(run_id)


def run(output, review_model):
    root = output.expanduser().absolute()
    root.mkdir(parents=True, exist_ok=False)
    root = root.resolve()
    repo = prepare_project(root)
    result = run_job(root, repo, TITLE, STEPS, review_model, role_player(review_model))
    save(root / "run.json", result)
    if result.get("result", {}).get("status") == "subtasks_passed":
        write_walkthrough(root, result)
    print(json.dumps({"job": result["run_id"], "state": result.get("state"),
                      "result": result.get("result", {}).get("status"), "receipt": str(root / "run.json")},
                     ensure_ascii=False, indent=2), flush=True)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="全新目录，保存项目、两个提交及测试回执")
    parser.add_argument("--live-reviewer", metavar="CODEX_MODEL", help="使用已登录的 Codex 实际按提交号评审")
    args = parser.parse_args()
    result = run(args.output, args.live_reviewer)
    if result.get("result", {}).get("status") != "subtasks_passed":
        sys.exit("检查 run.json 及该任务的 artifacts 目录以定位停止阶段。")
