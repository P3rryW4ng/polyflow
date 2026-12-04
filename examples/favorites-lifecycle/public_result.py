"""Publish a limited projection of a verified, archived synthetic Favorites job."""
import argparse
from collections import Counter
import json
from pathlib import Path
import re

from run import HERE, KEYS, TAG, read, record, require, safe_path, save, sha, verify


ROLES = ("coordinator", "developer", "tester", "reviewer")


def source_paths(names, prefix):
    for name in names:
        require(safe_path(name) == name and name.startswith(prefix)
                and re.fullmatch(r"app/src/(?:main|test)/[A-Za-z0-9_./-]+", name),
                "公开的业务文件须为本示例 app 下的源码或测试相对路径。")
    return sorted(names)


def public_summary(root, excerpt=""):
    verified = verify(root)
    case = read(record(root, "capture"))
    applied = read(record(root, "apply"))
    require(verified["state"] == "archived" and verified["status"] == "verified" and
            verified["remaining_job_files"] == ["archive.json"] and verified["owned_worktrees_removed"] == sorted(KEYS)
            and verified["manual_worktree_and_note_preserved"], "尚未完成归档核验。")
    require(applied["status"] in {"applied", "already_applied"} and
            set(applied["files"]) == set(case["postimages"]), "写回回执与已发布文件不同。")
    review = case["review"]
    checks = review["checks"]
    require(checks and all(c["passed"] is True for c in checks)
            and review["approved"] is True and review["standards_met"] is True, "没有对应版本的通过意见。")
    # Do not automatically copy arbitrary free text, absolute paths, or provider session identifiers.
    if excerpt:
        require(excerpt in review["reason"] and len(excerpt) <= 260 and
                not re.search(r"[\\/@~\x00-\x1f]|[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-|private_note|thread_id|role-docs", excerpt),
                "公开选句须逐字取自真实评语，限业务内容且不含环境标识。")
    calls = case["calls"]
    roles = {}
    for role in ROLES:
        selected = [c for c in calls if c["role"] == role]
        models = {c["model"] for c in selected}
        require(len(models) == 1 and all(c["backend"] == "codex" for c in selected)
                and re.fullmatch(r"gpt-[A-Za-z0-9.-]+", next(iter(models))), "岗位模型记录不符。")
        roles[role] = {"model": next(iter(models)), "calls": len(selected)}
    counts = {}
    for stage in ("baseline", "candidate"):
        run = case["junit"][stage]
        observed = Counter(c["status"] for c in run["cases"])
        require(observed["failed"] == run["failures"] and observed["skipped"] == run["skipped"]
                and observed["passed"] + observed["failed"] == run["executed"], "实际 JUnit 用例计数不匹配。")
        counts[stage] = {"executed": run["executed"], "passed": observed["passed"],
                         "failed": run["failures"], "skipped": run["skipped"]}
    release = read(record(root, "release"))
    require(release["tag"] == TAG and case["entry"]["tool"] == "polyflow.start_job"
            and case["entry"]["client"] in {"codex exec", "example stdio driver"}, "发布或入口身份不符。")
    report = {
        "request": (HERE / "request.txt").read_text().strip(),
        "job_sha256": sha(case["run_id"].encode()), "entry": case["entry"]["client"] + " → polyflow.start_job",
        "coordinator_strategy": verified["coordinator_strategy"], "roles": roles,
        "production_files": source_paths(case["changed_sources"], "app/src/main/"),
        "test_files": source_paths(case["changed_tests"], "app/src/test/"),
        "acceptance": {"total": len(checks), "passed": len(checks)},
        "gradle": {"task": case["junit"]["task"], **counts},
        "review": {"approved": True, "standards_met": True, "reason_sha256": sha(review["reason"].encode())},
        "delivery": {"base": case["base"], "candidate_tree": verified["candidate_tree"],
                     "patch_sha256": verified["patch_sha256"], "evidence_id": verified["evidence_id"],
                     "capture_sha256": verified["capture_sha256"], "writeback": applied["status"],
                     "release_commit": verified["release_commit"], "local_tag": TAG, "tag_object": verified["tag_object"]},
        "archive": {"state": "archived", "removed_files": verified["removed_files"], "removed_bytes": verified["removed_bytes"],
                    "removed_owned_worktrees": sorted(KEYS), "retained_job_files": ["archive.json"],
                    "manual_worktree_and_note_preserved": True},
    }
    if excerpt:
        report["review"]["excerpt"] = excerpt
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path, help="已完成归档的示例运行目录")
    targets = parser.add_mutually_exclusive_group()
    targets.add_argument("--write", type=Path, help="写入公开 JSON；省略时输出至终端")
    targets.add_argument("--check", type=Path, help="用真实回执只读核对已发布的 JSON 及其中业务选句")
    parser.add_argument("--excerpt", help="可选，填写已人工选定可公开的评审原文片段")
    args = parser.parse_args()
    root = args.output.expanduser().resolve(strict=True)
    previous = read(args.check) if args.check else None
    excerpt = args.excerpt if args.excerpt is not None else (previous or {}).get("review", {}).get("excerpt", "")
    result = public_summary(root, excerpt)
    if args.check:
        require(result == previous, "公开摘要与已归档运行不符。")
        print("公开摘要与真实归档回执一致。")
    elif args.write:
        destination = args.write.expanduser().resolve()
        require(not destination.is_relative_to(root), "请将公开摘要放在原始实验目录之外。")
        save(destination, result)
    else:
        print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
