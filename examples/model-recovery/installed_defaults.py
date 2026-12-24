"""Check a local release offline. Optional reports verify settings only, independently of the ZIP."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from uuid import uuid4


ROOT = Path(__file__).resolve().parents[2]
SKILL = Path("skills/polyflow/scripts/polyflow.py")
DEFAULTS = {"idle_timeout_seconds": 150, "total_timeout_seconds": 900}


def require_defaults(env):
    """Call on the final launch environment, before starting the host or any role."""
    forbidden = {"ROLE_CODEX_BIN", "ROLE_CLAUDE_BIN", "DEMO_EVENTS", "DEMO_PROGRESS"}
    found = sorted(k for k in env if k in forbidden or k.startswith("POLYFLOW_CODEX_"))
    if found:
        raise ValueError("默认配置验收禁止覆盖 " + ", ".join(found))


def check_timing(timing):
    if not isinstance(timing, dict) or any(timing.get(k) != v for k, v in DEFAULTS.items()):
        raise ValueError("turn_timing 与默认空闲或总时限不符。")
    if any(type(timing.get(k)) is not int or timing[k] < 0 for k in ("progress_events", "elapsed_ms", "max_idle_ms")):
        raise ValueError("缺少有效的进度计数或耗时。")
    last = timing["last_progress_ms"]
    if ((timing["progress_events"] == 0 and last is not None)
            or (timing["progress_events"] > 0 and (type(last) is not int or not 0 <= last <= timing["elapsed_ms"]))
            or timing["max_idle_ms"] > timing["elapsed_ms"]):
        raise ValueError("进度与耗时记录不一致。")


def check_release(directory):
    require_defaults(os.environ)
    with tempfile.TemporaryDirectory() as scratch:
        root = Path(scratch).resolve()
        env = dict(PATH="", HOME=str(root), CODEX_THREAD_ID=str(uuid4()),
                   POLYFLOW_SKILL_HOME=str(root / "installed"), POLYFLOW_RELEASE_DIR=str(directory.resolve()))
        plan = json.loads(subprocess.check_output([sys.executable, "-IB", ROOT / SKILL, "check"],
                                                 cwd=root, env=env, timeout=30))
        target = Path(plan["target"])
        # Stop before activate's authenticated model discovery. install verifies the ZIP and CLI.
        probe = """import json, runpy, sys, time
from pathlib import Path
runpy.run_path(sys.argv[1])["install"](json.load(sys.stdin), Path(sys.argv[2]))
sys.path.insert(0, sys.argv[2])
import provider_codex
print(json.dumps(provider_codex._TurnTimer(None).receipt(time.monotonic())))
"""
        timing = json.loads(subprocess.check_output([sys.executable, "-IB", "-c", probe, ROOT / SKILL, target],
                                                   input=json.dumps(plan).encode(), cwd=root, env=env, timeout=30))
        for name in (SKILL, Path("skills/polyflow/SKILL.md")):
            if (target / name).read_bytes() != (ROOT / name).read_bytes():
                raise ValueError("候选包与验收入口的 Skill 版本不一致。")
        check_timing(timing)
        return dict(version=plan["version"], sha256=plan["sha256"], **DEFAULTS)


def check_report(path):
    report = json.loads(path.read_bytes())
    # Android offline stages store the same Rooms log alongside the report.
    calls = report["model_calls"] if "model_calls" in report else json.loads(path.with_name("calls.json").read_bytes())
    if not isinstance(calls, list) or not all(isinstance(call, dict) for call in calls):
        raise ValueError("岗位调用清单无效。")
    checked = []
    for call in calls:
        if call.get("failure_kind") and "receipt" not in call:
            continue
        receipt = call.get("receipt")
        if (not isinstance(receipt, dict) or receipt.get("backend") != "codex"
                or not receipt.get("role") or receipt["role"] != call.get("role")
                or not receipt.get("model") or receipt["model"] != call.get("requested_model")
                or receipt["model"] in {"demo-main", "demo-backup"}
                or receipt.get("model_source") != "thread/start.model"):
            raise ValueError("缺少可核对的 Codex 回执，或使用了演示模型。")
        source = "thread/start.reasoningEffort" if receipt["reasoning_effort"] else None
        if receipt["reasoning_effort_source"] != source:
            raise ValueError("推理强度并非来自默认模型设置。")
        check_timing(receipt.get("turn_timing"))
        checked.append(receipt)
    if not checked:
        raise ValueError("未找到成功的 Codex 回执。")
    return dict(checked_receipts=len(checked), failed_without_receipt=len(calls) - len(checked),
                roles=sorted({r["role"] for r in checked}),
                max_elapsed_ms=max(r["turn_timing"]["elapsed_ms"] for r in checked))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("release", type=Path, help="含 polyflow-release.json 与候选 ZIP 的本地目录")
    parser.add_argument("--report", type=Path, action="append", default=[], help="逐一核对已有 report.json，可重复")
    args = parser.parse_args()
    try:
        release = check_release(args.release)
        reports = [check_report(path) for path in args.report]
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        parser.error(str(error))
    print(json.dumps(dict(installed=release, reports=reports), indent=2))
