"""Submit the example's natural-language request through a real Codex client and its MCP tool."""
import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tomllib

from run import HERE, REQUEST_ID, ROOT, job_id, window_receipt
from common import save


def submit(root):
    state = root / "state"
    console = state / "console"
    config = tomllib.loads((console / ".codex/config.toml").read_text())["mcp_servers"]["polyflow"]
    if (Path(config["command"]).resolve() != Path(sys.executable).resolve()
            or config["args"] != ["-I", str(ROOT / "server.py")] or config["env"]["POLYFLOW_STATE"] != str(state)):
        raise ValueError("控制台未绑定此次实验与本仓库的 Polyflow。")
    args = {"title": (HERE / "request.txt").read_text().strip(), "files": [], "request_id": REQUEST_ID}
    run_id = job_id(root)
    receipt = root / "records" / "codex-window.json"
    if receipt.exists():
        window_receipt(root, args)
        print("已有同号 Codex 调用回执", run_id)
        return
    jobs = state / "jobs"
    already_exists = (jobs / run_id).is_dir()
    if (root / "records/capture.json").exists() or (jobs / run_id / "archive.json").exists():
        raise ValueError("工单交付证据已冻结；请读取原始派单回执。")
    if jobs.is_dir() and any(p.is_dir() and not p.name.startswith(".") and p.name != run_id for p in jobs.iterdir()):
        raise ValueError("示例状态目录已有其他工单。")
    codex = shutil.which("codex")
    if not codex:
        raise ValueError("需要可执行且已登录的 Codex CLI。")
    cmd = [codex, "exec", "--json", "--ephemeral", "--ignore-user-config", "-s", "read-only", "-C", str(console)]
    # Supply the same project connection explicitly so a new, untrusted demo
    # directory does not require any change to the user's saved trust settings.
    settings = {"command": config["command"], "args": config["args"],
                "enabled_tools": ["start_job"], "tools.start_job.approval_mode": "approve",
                "startup_timeout_sec": 20, "tool_timeout_sec": 180}
    for key, value in {**settings, **{"env." + k: v for k, v in config["env"].items()}}.items():
        cmd.extend(["-c", "mcp_servers.polyflow." + key + "=" + json.dumps(value, ensure_ascii=False)])
    prompt = ("请在这个绑定项目的 Codex 主窗口为我提交以下一张工单。使用 polyflow 的 start_job 工具一次，"
              "参数逐字采用下列 JSON。取得 run_id 后直接返回这个编号，后续验收由同一工单的控制台处理。\n"
              + json.dumps(args, ensure_ascii=False))
    response = subprocess.run([*cmd, "-"], input=prompt, text=True, capture_output=True, cwd=console, timeout=300)
    events = [json.loads(line) for line in response.stdout.splitlines() if line.strip()]
    calls = [ev["item"] for ev in events if ev.get("type") == "item.completed"
             and ev.get("item", {}).get("type") == "mcp_tool_call"]
    matches = [c for c in calls if c.get("server") == "polyflow" and c.get("tool") == "start_job"]
    if response.returncode or len(matches) != 1 or len(calls) != 1:
        raise ValueError(f"Codex 未交回唯一的派单回执（exit={response.returncode}, MCP 调用数={len(calls)}）。"
                         "请核对本机 Codex 登录、项目 MCP 连接和状态目录后，用相同 request_id 再连接。")
    call = matches[0]
    actual_args = call["arguments"]
    if isinstance(actual_args, str):
        actual_args = json.loads(actual_args)
    reply = call.get("result") or {}
    if call.get("status") != "completed" or reply.get("isError") or actual_args != args:
        details = {"status": call.get("status"), "same_arguments": actual_args == args,
                   "tool_error": call.get("error"), "server_message": reply.get("content", [])}
        raise ValueError("Codex 主窗口未收到成功的同参工具回执。 " + json.dumps(details, ensure_ascii=False)[:1600])
    data = json.loads(next(v["text"] for v in reply["content"] if v["type"] == "text"))
    if data.get("run_id") != run_id:
        raise ValueError("MCP 回执中的工单号与示例绑定不符。")
    save(receipt, {"client": "codex exec", "transport": "MCP stdio",
                   "tool": "polyflow.start_job", "arguments": args, "run_id": run_id,
                   "job_existed_before_call": already_exists, "state_on_return": data["state"]})
    print("Codex 已接续工单" if already_exists else "Codex 已派单", run_id, data["state"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    try:
        submit(parser.parse_args().output.resolve(strict=True))
    except (OSError, ValueError, KeyError, subprocess.TimeoutExpired) as error:
        sys.exit(str(error))
