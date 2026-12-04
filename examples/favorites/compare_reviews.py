"""Submit two behaviorally equivalent navigation patches to the same live reviewer."""
import argparse
from pathlib import Path
import sys

import run as demo
from common import git, read, save

REQUEST = ":app 首页在原有 Tab 后追加「收藏」。点开后按输入顺序显示当前用户的收藏标题，保留原首页内容。"
HOME = demo.JAVA + "HomePage.java"
REUSE = "return FavoritesList.rows(savedTitles);"
COPY = "return new ArrayList<>(savedTitles);"


def deliveries(model, duplicate):
    fixed_roles = demo.role_player(model)

    def reply(backend, selected, role, docs, schema):
        if role == "coordinator":
            contract = {"summary": REQUEST, "terms": [], "questions": [], "bindings": [],
                        "acceptance": [{"id": "B1", "verification": "test",
                                        "evidence": [{"ref": "chat", "quote": REQUEST}],
                                        "verification_hint": "依次打开首页和收藏，核对原内容及收藏标题顺序。"}]}
            return contract, {"role": role, "source": "public scripted example"}
        answer, receipt = fixed_roles(backend, selected, role, docs, schema)
        if role == "developer" and duplicate:
            file, = answer["files"]
            if file["path"] != HOME or file["content"].count(REUSE) != 1:
                raise ValueError("首页示例已变更，请更新两种实现的对照位置。")
            file["content"] = file["content"].replace(REUSE, COPY)
        return answer, receipt
    return reply


def collect(root, repo, run):
    folder = Path("state/jobs") / run["run_id"] / "artifacts/steps/01"
    batch = run.get("result", {})
    row = {"job": run["run_id"], "status": batch.get("status", run["state"]),
           "artifacts": folder.as_posix()}
    if not (root / folder / "review.json").is_file():
        row["reason"] = batch.get("reason") or run.get("error") or "未取得生产评审回执。"
        return row
    report = read(root / folder / "report.json")
    review = read(root / folder / "review.json")
    evidence_path = folder / "android/gradle-evidence.json"
    task, = read(root / evidence_path)["tasks"]
    reviewer = next(c for c in report["model_calls"] if c["role"] == "reviewer")
    receipt = reviewer["receipt"]
    commit = batch["steps"][0]["commit"]
    row.update(commit=commit, parent=git(repo, "rev-parse", commit + "^").stdout.decode().strip(),
               model=receipt["model"], backend=receipt["backend"], thread=receipt["thread_id"],
               review=review, evidence=evidence_path.as_posix(), gradle_task=task["task"],
               regression=batch.get("final_regression", {}).get("status"))
    if report.get("failure_kind"):
        row["failure_kind"] = report["failure_kind"]
    for phase in ("baseline", "candidate"):
        result = task[phase]
        row[phase] = {key: result[key] for key in ("status", "executed", "failures", "skipped", "cases")}
    return row


def verify(root, repo, base, model, rows):
    reuse, duplicate = rows["reuse"], rows["duplicate"]
    if any("review" not in row for row in rows.values()):
        return {"both_reviewed": False}
    folders = [root / row["artifacts"] for row in rows.values()]
    reason = duplicate["review"]["reason"]
    paths = git(repo, "diff", "--name-only", reuse["commit"], duplicate["commit"]).stdout.decode().splitlines()
    versions = [git(repo, "show", row["commit"] + ":" + HOME).stdout.decode() for row in rows.values()]
    return {
        "same_parent": all(row["parent"] == base for row in rows.values()),
        "only_changed_expression": paths == [HOME] and versions[0].count(REUSE) == 1
                                   and versions[0].replace(REUSE, COPY) == versions[1],
        "same_task_and_rules": all((folders[0] / name).read_bytes() == (folders[1] / name).read_bytes()
                                   for name in ("sources.json", "contract.json", "standards.json"))
                               and "FAV-01" in read(folders[0] / "standards.json")["project"]["QUALITY.md"],
        "same_fresh_reviewer": all(row["model"] == model and row["backend"] == "codex" for row in rows.values())
                               and reuse["thread"] != duplicate["thread"],
        "same_four_green_tests": reuse["candidate"] == duplicate["candidate"]
                                 and all(row["gradle_task"] == demo.TASK and row["candidate"]["status"] == "passed"
                                         and row["candidate"]["executed"] == 4 and not row["candidate"]["skipped"]
                                         and not row["candidate"]["failures"] for row in rows.values()),
        "signed_candidates": all(row["review"]["commit"] == row["commit"] for row in rows.values()),
        "behavior_accepted_in_both": all([(c["id"], c["passed"]) for c in row["review"]["checks"]]
                                         == [("B1", True)] for row in rows.values()),
        "reuse_approved": reuse["status"] == "subtasks_passed" and reuse["regression"] == "passed"
                          and reuse["review"]["approved"] is True and reuse["review"]["standards_met"] is True,
        "duplicate_rejected": duplicate["status"] == "needs_changes"
                              and duplicate.get("failure_kind") == "review_changes_requested"
                              and duplicate["review"]["approved"] is False
                              and duplicate["review"]["standards_met"] is False,
        "duplicate_finding_names_rule_and_location": all(word in reason for word in ("FAV-01", "HomePage", "open")),
    }


def compare(output, model):
    root = output.expanduser().resolve()
    root.mkdir(parents=True, exist_ok=False)
    repo = demo.prepare_project(root, list_ready=True)
    base = git(repo, "rev-parse", "HEAD").stdout.decode().strip()
    rows = {}
    for variant in ("reuse", "duplicate"):
        result = demo.run_job(root, repo, REQUEST, [REQUEST], model, deliveries(model, variant == "duplicate"))
        rows[variant] = collect(root, repo, result)
        print(variant, rows[variant]["status"], flush=True)
    checks = verify(root, repo, base, model, rows)
    save(root / "comparison.json", {"base": base, "request": REQUEST, "variants": rows, "checks": checks})
    print(root / "comparison.json", flush=True)
    return all(checks.values())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path, help="全新目录，保存业务仓、评审和测试记录")
    parser.add_argument("--live-reviewer", required=True, metavar="CODEX_MODEL", help="已登录、可用的 Codex 模型")
    args = parser.parse_args()
    if not compare(args.output, args.live_reviewer):
        sys.exit("实际结果未满足本次对照目标，请检查 comparison.json 和对应作业的原始记录。")
