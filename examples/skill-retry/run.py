"""Validate the two original request UUID spellings in one real Codex chat."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import queue
import shlex
import shutil
import subprocess
import sys
import threading
import time

ROOT = Path(__file__).resolve().parents[2]
TITLE = "请把发货天数为整数 0 时的提示改成「今天发货」，其他输入沿用现有行为。"
UPPER = "85671634-C2C1-479E-B580-E221D700EFA1"
LOWER = "85671634-c2c1-479e-b580-e221d700efa1"


def at():
    return datetime.now(timezone.utc).isoformat()


def write(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def append(path, data):
    with path.open("a") as stream:
        stream.write(json.dumps(data, ensure_ascii=False) + "\n")


def command_args(command):
    parts = shlex.split(command)
    if len(parts) == 3 and Path(parts[0]).name in {"sh", "zsh", "bash"} and "c" in parts[1]:
        return shlex.split(parts[2])
    return parts


class CodexChat:
    def __init__(self, process, output):
        self.process = process
        self.output = output
        self.sequence = 0
        self.events = queue.Queue()

        def read():
            for line in process.stdout:
                self.events.put(json.loads(line))
            self.events.put(None)

        threading.Thread(target=read, daemon=True).start()

    def send(self, message):
        self.process.stdin.write(json.dumps(message, ensure_ascii=False) + "\n")
        self.process.stdin.flush()

    def event(self):
        event = self.events.get(timeout=60)
        if event is None:
            raise RuntimeError("Codex app-server stopped")
        append(self.output / "events.jsonl", {"at": at(), "event": event})
        return event

    def rpc(self, method, params):
        self.sequence += 1
        self.send({"id": self.sequence, "method": method, "params": params})
        while True:
            event = self.event()
            if event.get("id") == self.sequence and "method" not in event:
                if "error" in event:
                    raise RuntimeError(event["error"])
                return event["result"]

    def turn(self, thread, text, expected=(), *skills):
        inputs = [{"type": "text", "text": text, "text_elements": []}]
        inputs += [{"type": "skill", "name": "polyflow", "path": str(skill)} for skill in skills]
        turn = self.rpc("turn/start", {"threadId": thread, "input": inputs})["turn"]["id"]
        record = {"chat_id": thread, "turn_id": turn, "input": text, "approvals": [], "commands": [], "reply": ""}
        while True:
            event = self.event()
            method, params = event.get("method"), event.get("params", {})
            if method == "item/commandExecution/requestApproval":
                command = command_args(params.get("command") or "")
                allowed = (params["threadId"] == thread and params["turnId"] == turn and
                           bool(command) and Path(command[0]).name.startswith("python3") and command[1:] in expected)
                decision = "accept" if allowed else "decline"
                approval = {"at": at(), "command": command, "reason": params.get("reason"), "decision": decision}
                record["approvals"].append(approval)
                append(self.output / "approvals.jsonl", {"turn_id": turn, **approval})
                self.send({"id": event["id"], "result": {"decision": decision}})
            elif method == "item/permissions/requestApproval":
                self.send({"id": event["id"], "result": {"permissions": {}, "scope": "turn"}})
            elif params.get("turnId") == turn and method == "item/completed":
                item = params["item"]
                if item["type"] == "commandExecution":
                    record["commands"].append(item)
                elif item["type"] == "agentMessage" and item.get("phase") != "commentary":
                    record["reply"] = item["text"]
            elif method == "turn/completed" and params["turn"]["id"] == turn:
                record["completed_at"] = at()
                append(self.output / "dialogue.jsonl", record)
                print(record["completed_at"], text.splitlines()[0], record["reply"].splitlines()[:2], flush=True)
                assert params["turn"]["status"] == "completed", params
                return record


def command_receipt(turn, expected):
    matching = []
    for item in turn["commands"]:
        command = command_args(item["command"])
        if command and Path(command[0]).name.startswith("python3") and command[1:] == expected:
            matching.append(item)
    complete, = matching
    data = next(json.loads(line) for line in complete["aggregatedOutput"].splitlines() if line.startswith("{"))
    return {"exit_code": complete["exitCode"], "result": data}


def snapshot(project):
    return {str(p.relative_to(project)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in project.rglob("*") if p.is_file()}


class WorkerMonitor:
    def __init__(self, output, runtime):
        self.output = output
        self.worker = str(runtime / "server.py") + " --worker "
        self.observed = set()
        self.lock = threading.Lock()
        self.stop = threading.Event()

    def observe(self):
        with self.lock:
            process_list = subprocess.check_output(["/bin/ps", "-axo", "pid=,command="], text=True, timeout=3)
            for line in process_list.splitlines():
                if self.worker in line:
                    pid, command = line.split(maxsplit=1)
                    if int(pid) not in self.observed:
                        self.observed.add(int(pid))
                        append(self.output / "workers.jsonl", {"at": at(), "pid": int(pid), "command": command})

    def watch(self):
        while not self.stop.wait(0.15):
            self.observe()

    def snapshot(self):
        self.observe()
        with self.lock:
            return sorted(self.observed)


def validate(chat, out, ordinary, runtime_root, skill, manifest, env, workers):
    chat.rpc("initialize", {"clientInfo": {"name": "polyflow-skill-retry", "version": "1"},
                            "capabilities": {"experimentalApi": True}})
    chat.send({"method": "initialized"})
    assert not runtime_root.exists() and not list(ordinary.iterdir())
    servers = chat.rpc("mcpServerStatus/list", {})["data"]
    assert all(server.get("name") != "polyflow" for server in servers)
    thread = chat.rpc("thread/start", {"cwd": str(ordinary), "model": "gpt-6.2-sol",
                                     "effort": "medium", "sandbox": "read-only",
                                     "approvalPolicy": "on-request"})["thread"]["id"]
    write(out / "preinstall.json", {"chat_id": thread, "ordinary_cwd": str(ordinary),
                                   "runtime_exists": False, "polyflow_mcp": False})
    helper = ["-I", str(skill.parent / "scripts/polyflow.py")]
    activation = [*helper, "activate", "--sha256", manifest["sha256"]]
    installation_turn = chat.turn(thread, "$polyflow on", [activation], skill)
    assert any(a["decision"] == "accept" and a["command"][1:] == activation for a in installation_turn["approvals"])
    installation = command_receipt(installation_turn, activation)
    installed = installation["result"]
    assert installation["exit_code"] == 0 and installed["enabled"] is True
    assert installed["chat_id"] == thread and all(installed[k] == v for k, v in manifest.items())
    assert installed["action"] == "install" and installed["local_release"] is True
    workspace = runtime_root / "sample/project"
    baseline = snapshot(workspace)
    assert baseline and installed["workspace"] == str(workspace)
    assert not (runtime_root / "sample/state/console").exists()
    jobs_dir = runtime_root / "sample/state/jobs"
    def state():
        jobs = sorted(path.parent.name for path in jobs_dir.glob("*/status.json")
                      if not path.parent.name.startswith("."))
        pids = workers.snapshot()
        return {"jobs": jobs, "job_count": len(jobs), "worker_pids": pids, "worker_starts_observed": len(pids)}

    def submit(request_id, title):
        command = [*helper, "start", "--request-id", request_id, "--title", title]
        prompt = ("通过 Polyflow Skill 执行下面一条派单验收命令，使用正常宿主审批。"
                  "逐字保留参数，包括请求 UUID 大小写和需求原文。只执行一次，按工具实际返回报告结果。\n"
                  + shlex.join(["python3", *command]))
        turn = chat.turn(thread, prompt, [command])
        approval, = [a for a in turn["approvals"] if a["decision"] == "accept" and a["command"][1:] == command]
        result = command_receipt(turn, command)
        row = {"raw_request_id": request_id, "title": title, "approved_at": approval["at"],
               "cli_return": result, "background": state()}
        append(out / "dispatch.jsonl", row)
        return row

    initial = state()
    assert initial["job_count"] == initial["worker_starts_observed"] == 0
    first = submit(UPPER, TITLE)
    result = first["cli_return"]
    assert result["exit_code"] == 0 and result["result"]["chat_id"] == thread
    run = result["result"]["run_id"]
    assert first["background"]["jobs"] == [run] and first["background"]["worker_starts_observed"] == 1
    request = jobs_dir / run / "request.json"
    original = request.read_bytes()
    assert json.loads(original)["title"] == TITLE

    retry = submit(LOWER, TITLE)
    assert retry["cli_return"]["exit_code"] == 0 and retry["cli_return"]["result"]["run_id"] == run
    assert retry["cli_return"]["result"]["chat_id"] == thread
    assert retry["background"] == first["background"]
    status_command = [*helper, "status"]
    running = chat.turn(thread, "$polyflow status", [], skill)
    active = command_receipt(running, status_command)["result"]
    assert active["run_id"] == run and active["chat_id"] == thread

    for request_id, title, error in (("not-a-uuid", TITLE, "请求 UUID 无效"), (LOWER, "另一条需求", "已绑定其他输入")):
        rejected = submit(request_id, title)
        assert rejected["cli_return"]["exit_code"] != 0 and error in rejected["cli_return"]["result"]["error"]
        assert rejected["background"] == first["background"] and request.read_bytes() == original

    deadline = time.monotonic() + 900
    while time.monotonic() < deadline:
        report = json.loads(subprocess.check_output([sys.executable, "-I", str(Path(installed["target"]) / "manage.py"),
                            "--state", str(jobs_dir.parent), "status", run, "--wait", "10"],
                            env=env, cwd=ordinary, timeout=25))
        if report["state"] != "running":
            break
    else:
        raise RuntimeError("Timed out waiting for the job")
    write(out / "terminal.json", report)
    final_status = chat.turn(thread, "$polyflow status", [], skill)
    final = command_receipt(final_status, status_command)["result"]
    assert final["run_id"] == run and final["chat_id"] == thread
    assert state() == first["background"] and snapshot(workspace) == baseline
    assert report["result"]["status"] == "passed"
    artifacts = Path(report["artifacts_dir"])
    evidence = json.loads((artifacts / "evidence.json").read_text())
    review = json.loads((artifacts / "review.json").read_text())
    calls = report["result"]["model_calls"]
    assert sum(call["role"] == "coordinator" for call in calls) == 1
    assert evidence["gate"] and review["approved"] and review["evidence_id"] == report["result"]["evidence_id"]
    assert final["handoff"]["phase"] == "awaiting_writeback_confirmation"
    write(out / "verification.json", {"chat_id": thread, "run_id": run, "installed": installed,
          "before": initial, "first": first, "retry": retry, "active_roles": active["active_roles"],
          "tests": {phase: {key: evidence[phase][key] for key in ("executed", "failures", "skipped", "status")}
                    for phase in ("baseline", "candidate")},
          "review": review, "prior_attempt": report["result"].get("prior_attempt"),
          "role_calls": [call["role"] for call in calls], "workspace_unchanged": True,
          "status": final["handoff"]})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--auth-file", type=Path, required=True)
    args = parser.parse_args()
    out = args.output.resolve()
    release = args.release_dir.resolve(strict=True)
    manifest = json.loads((release / "polyflow-release.json").read_text())
    out.mkdir(mode=0o700)
    ordinary, host, runtime_root = out / "ordinary", out / "codex-home", out / "installed"
    ordinary.mkdir()
    skills = host / "skills"
    skills.mkdir(parents=True, mode=0o700)
    shutil.copytree(ROOT / "skills/polyflow", skills / "polyflow")
    auth = host / "auth.json"
    with os.fdopen(os.open(auth, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as target:
        target.write(args.auth_file.read_bytes())
    env = {k: v for k, v in os.environ.items() if not k.startswith("POLYFLOW_") and k != "CODEX_THREAD_ID"}
    env.update(CODEX_HOME=str(host), POLYFLOW_SKILL_HOME=str(runtime_root), POLYFLOW_RELEASE_DIR=str(release))
    runtime = runtime_root / "runtimes" / (manifest["version"] + "-" + manifest["sha256"][:16])
    workers = WorkerMonitor(out, runtime)
    worker_watch = threading.Thread(target=workers.watch, daemon=True)
    worker_watch.start()
    try:
        with (out / "codex.stderr").open("w") as stderr:
            process = subprocess.Popen(["codex", "app-server", "--listen", "stdio://", "--disable", "plugins",
                                        "--disable", "apps", "--disable", "memories"], cwd=ordinary, env=env,
                                       stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=stderr, text=True)
            try:
                validate(CodexChat(process, out), out, ordinary, runtime_root, skills / "polyflow/SKILL.md",
                         manifest, env, workers)
            finally:
                process.terminate()
                process.wait(timeout=8)
    finally:
        workers.stop.set()
        worker_watch.join(timeout=4)
        auth.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
