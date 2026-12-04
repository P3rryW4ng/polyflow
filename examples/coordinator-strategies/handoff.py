"""Give the completed two-stage contract to the existing Android delivery pipeline."""
import argparse
from pathlib import Path

from run import MODEL, digest, materials, require
from android_bridge import run_android_job
from common import ROLES, read, save, sha
from rooms import Rooms


def handoff(experiment):
    manifest, standards, _, _, sources = materials(experiment)
    source = experiment / "cases" / "complete" / "extract-check-v1"
    contract = read(source / "contract.json")
    trace = read(source / "trace.json")
    require(trace["strategy"] == "extract-check-v1" and trace["contract_sha256"] == digest(contract),
            "协调者的合同与运行回执不符。")
    require(not contract["questions"], "完整题面的协调者仍有问题，请先澄清。")
    out = experiment / "handoff"
    out.mkdir(exist_ok=False)
    save(out / "sources.json", sources["complete"])
    repo = experiment / "project"
    rooms = Rooms(repo, {role: {"backend": "codex", "model": MODEL} for role in ROLES})
    result = run_android_job(repo, manifest["base"], rooms, contract, standards, out,
                             {"require_red": True, "gradle_version": "8.13"})
    save(out / "result.json", result)
    save(out / "calls.json", rooms.calls)
    summary = {"status": result["status"], "strategy": trace["strategy"], "contract_sha256": digest(contract),
               "base": manifest["base"], "calls": [{"role": c["role"], "model": c.get("receipt", {}).get("model")}
                                                   for c in rooms.calls]}
    if "reason" in result:
        summary["reason"] = result["reason"]
    save(out / "summary.json", summary)
    print(summary["status"], out / "summary.json", flush=True)
    return result["status"] == "passed"


def first_report(experiment):
    """Summarize the original delivery and cross-check its actual Gradle and review records."""
    manifest, _, _, _, _ = materials(experiment)
    out = experiment / "handoff"
    android = out / "android"
    summary = read(out / "summary.json")
    contract = read(experiment / "cases/complete/extract-check-v1/contract.json")
    evidence = read(android / "gradle-evidence.json")
    review = read(out / "review.json")
    patch_sha = sha((android / "change.patch").read_bytes())
    change = digest({"base_commit": manifest["base"], "patch_sha256": patch_sha})
    require(summary["contract_sha256"] == digest(contract) and summary["base"] == evidence["base_commit"] == manifest["base"]
            and review["change_id"] == evidence["change_id"] == change and review["evidence_id"] == digest(evidence),
            "原始合同、候选或测试证据未能与评审对应。")
    calls = []
    for call in read(out / "calls.json"):
        receipt = call["receipt"]
        require(receipt["role"] == call["role"] and receipt["model"] == MODEL and receipt["environment_access"] is False,
                "原始下游岗位的调用回执与配置不符。")
        calls.append({"role": call["role"], "model": receipt["model"]})
    tests = []
    for task in evidence["tasks"]:
        record = {"task": task["task"]}
        for phase in ("baseline", "candidate"):
            result = task.get(phase)
            if result is None:
                continue
            folder = android / result["artifact_dir"]
            require(result == read(folder / "gradle.json") and result["xml_sha256"]
                    and all(sha((folder / name).read_bytes()) == expected for name, expected in result["xml_sha256"].items()),
                    "Gradle 记录或原始 JUnit XML 已发生变化。")
            record[phase] = {key: result[key] for key in ("executed", "failures", "skipped", "cases")}
        tests.append(record)
    return {"status": summary["status"], "contract_sha256": digest(contract), "base": manifest["base"],
            "production_patch_sha256": sha((android / "production.patch").read_bytes()), "calls": calls,
            "tests": tests, "first_review": review}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path, help="已完成协调者对照的本地实验目录")
    parser.add_argument("--verify-first", action="store_true", help="只读核对已完成的首次交接")
    args = parser.parse_args()
    root = args.output.expanduser().resolve()
    if args.verify_first:
        report = first_report(root)
        print(report["status"], report["contract_sha256"])
    else:
        raise SystemExit(0 if handoff(root) else 1)
