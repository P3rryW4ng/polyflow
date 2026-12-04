"""Independently review one mixed-tabs candidate with its original contract and device evidence."""
import argparse
import fcntl
from pathlib import Path
import sys

EXAMPLE = Path(__file__).resolve().parent
sys.path.insert(0, str(EXAMPLE.parents[1]))
from common import canonical, git, read, safe_path, save, sha
from rooms import Rooms
from workflow import check_review, review_schema, REVIEW_GUIDE


def require(condition, message):
    if not condition:
        raise ValueError(message)


def receipt_ok(receipt, role, model):
    return (receipt.get("role") == role and receipt.get("backend") == "codex"
            and receipt.get("model") == model and receipt.get("environment_access") is False
            and receipt.get("reachable_mcp_services") == 0 and bool(receipt.get("thread_id"))
            and bool(receipt.get("turn_id")) and receipt["turn_id"] == receipt.get("response_id"))


def review_inputs(root, arm):
    from device_check import COMPOSE_SCENES, SCENES, load_evidence

    experiment = read(root / "experiment.json")
    require(((arm in ("before", "after") and experiment["example"] == "mixed-tabs")
             or (arm == "after" and experiment["example"] == "compose-home"))
            and experiment["request"] == "新增收藏 Tab", "不是双栈示例中的对照作业。")
    model, base = experiment["model"], experiment["base"]
    job = safe_path(experiment["jobs"][arm])
    folder = root / arm / "jobs" / job / "artifacts"
    repo = root / "project"
    android = folder / "android"
    report = read(folder / "report.json")
    run = read(android / "report.json")
    contract = read(folder / "contract.json")
    initial = read(folder / "review.json")
    gradle = read(android / "gradle-evidence.json")
    patch = (android / "change.patch").read_bytes()
    patch_id = sha(patch)
    change = sha(canonical({"base_commit": base, "patch_sha256": patch_id}))
    original_evidence_id = sha(canonical(gradle))
    require(base == run["base_commit"] == report["base_commit"] == gradle["base_commit"]
            and run["patch_sha256"] == patch_id and run["change_id"] == gradle["change_id"] == change
            and run["evidence_id"] == original_evidence_id and gradle["checks"]["passed"],
            "原作业、基线补丁与 Gradle 的版本不一致。")
    initial_passed = check_review(initial, contract, change, original_evidence_id)
    require(run["status"] == report["status"] and run["status"] in ("passed", "needs_changes")
            and initial_passed == (run["status"] == "passed"), "初审状态与逐项结论不同。")

    device = load_evidence(root, arm)
    scenes = COMPOSE_SCENES if experiment["example"] == "compose-home" else SCENES
    require(device["base"] == base and device["job"] == job and device["change_id"] == change
            and device["patch_sha256"] == patch_id and tuple(c["scene"] for c in device["captures"]) == scenes,
            "设备验证与本单候选不一致。")
    role_parts = {}
    patches = []
    for role, name, key in (("developer", "production.patch", "changed_production"),
                            ("tester", "tests.patch", "changed_tests")):
        part = (android / name).read_bytes()
        patches.append(part)
        rows = git(repo, "apply", "--numstat", "-z", "-", data=part).stdout.rstrip(b"\0").split(b"\0")
        names = sorted(safe_path(row.split(b"\t", 2)[2].decode()) for row in rows)
        require(names == sorted(run[key]), "岗位补丁与实际文件清单不同。")
        calls = [c["receipt"] for c in report["model_calls"] if c["role"] == role and c.get("receipt")]
        require(calls and calls == [c["receipt"] for c in run["model_calls"] if c["role"] == role]
                and all(receipt_ok(c, role, model) for c in calls), "缺少可核对的独立岗位回执。")
        role_parts[role] = {"artifact": "android/" + name, "paths": names,
                            "patch_sha256": sha(part), "receipts": calls}
    require(b"".join(patches) == patch, "岗位补丁未能还原该示例的完整实际差异。")
    original_threads = [c["receipt"]["thread_id"] for c in report["model_calls"] if c.get("receipt")]
    require(len(set(original_threads)) == len(original_threads), "原作业复用了岗位线程。")
    capture_hashes = {capture["xml_sha256"] for capture in device["captures"]}
    hierarchies = {}
    for path in sorted((root / "device" / arm).glob("*.xml")):
        data = path.read_bytes()
        require(sha(data) in capture_hashes, "页面层级与已验证截图记录不同。")
        hierarchies[path.name] = data.decode()
    require(len(hierarchies) == len(device["captures"]), "页面层级记录不完整。")
    proof = {"gradle": gradle, "device": device, "role_deliveries": role_parts,
             "hierarchy_files": {k: sha(v.encode()) for k, v in hierarchies.items()}}
    if experiment["example"] == "compose-home":
        suite = (root / "device" / arm / "replay_assertions.py").read_bytes()
        require(sha(suite) == device["assertion_suite_sha256"], "设备回放断言与这次执行不符。")
        proof["supplemental_device_tests"] = {
            "producer": "公开示例的独立设备验证程序；原测试者的交付清单见 role_deliveries.tester。",
            "capture_command": "python3 examples/mixed-tabs/device_check.py EXPERIMENT after --replay-to NEW_DIRECTORY",
            "assertion_command": "python3 EXPERIMENT/device/after/replay_assertions.py EXPERIMENT/device/after",
            "script_sha256": sha(suite), "script": suite.decode(),
            "runtime": read(root / "device" / arm / "runtime.json")}
    evidence_id = sha(canonical(proof))
    discovery = read(android / "discovery.json")
    public = {p: git(repo, "show", base + ":" + safe_path(p)).stdout.decode() for p in discovery["public_files"]}
    if discovery.get("api_signatures"):
        public["api_signatures"] = discovery["api_signatures"]
    docs = {"task": read(android / "task.json"), "public_context": public, "contract": contract,
            "standards": read(folder / "standards.json"), "requirement_sources": read(folder / "sources.json"),
            "role_contract": REVIEW_GUIDE, "diff": patch.decode(), "gradle_evidence": gradle,
            "device_evidence": device, "ui_hierarchies": hierarchies, "role_deliveries": role_parts,
            "change_id": change, "evidence_id": evidence_id}
    if "supplemental_device_tests" in proof:
        docs["supplemental_device_tests"] = proof["supplemental_device_tests"]
    identity = {"job": job, "arm": arm, "model": model, "base": base, "change_id": change,
                "patch_sha256": patch_id, "evidence_id": evidence_id, "gradle_evidence_id": original_evidence_id,
                "initial_status": report["status"], "initial_review_sha256": sha((folder / "review.json").read_bytes()),
                "review_input_sha256": sha(canonical(docs)), "device_tree": device["tree"],
                "apk_sha256": device["apk_sha256"], "role_patch_sha256": {r:v["patch_sha256"] for r,v in role_parts.items()}}
    return docs, identity, original_threads


def run(root, arm, *, existing_only=False):
    root = Path(root).resolve(strict=True)
    require(arm in ("before", "after"), "未知对照组。")
    output = root / "device" / arm / "review-device.json"
    with output.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        docs, identity, prior_threads = review_inputs(root, arm)
        model = identity["model"]
        existing = output.exists()
        if existing:
            record = read(output)
            require(all(record.get(k) == v for k, v in identity.items()), "补充评审的输入或版本已变化。")
            review, receipt = record["review"], record["receipt"]
            require(record.get("result_sha256") == sha(canonical([review, receipt])), "保存的评审内容与回执已变化。")
        else:
            require(not existing_only, "该组尚未运行补充评审。")
            rooms = Rooms(root / "project", {"reviewer": {"backend": "codex", "model": model}})
            schema = review_schema(docs["contract"], identity["change_id"], identity["evidence_id"])
            review = rooms.call("reviewer", docs, schema)
            receipt = rooms.calls[-1]["receipt"]
        require(receipt_ok(receipt, "reviewer", model) and receipt["thread_id"] not in prior_threads,
                "未取得独立评审线程的真实回执。")
        approved = check_review(review, docs["contract"], identity["change_id"], identity["evidence_id"])
        result = {**identity, "verified": True, "approved": approved, "receipt": receipt, "review": review,
                  "result_sha256": sha(canonical([review, receipt]))}
        if existing:
            require(record == result, "已保存的补充评审与核验结果不同。")
        else:
            require(review_inputs(root, arm)[1] == identity, "评审期间证据发生变化。")
            save(output, result)
        return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--arm", required=True, choices=("before", "after"))
    parser.add_argument("--verify-only", action="store_true", help="重验现有回执")
    args = parser.parse_args()
    result = run(args.output, args.arm, existing_only=args.verify_only)
    print(args.arm, "approved" if result["approved"] else "needs_changes", result["evidence_id"])
