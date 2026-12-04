"""Run the paired experiment using the public Polyflow MCP tools."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

EXAMPLE = Path(__file__).resolve().parent
TOOL = EXAMPLE.parents[1]
SAMPLE_REVISION = "6cdbc641c231836ca16df1b76e03c2d567737b10"
ROLE_MODELS = {"coordinator": "gpt-6.2-astra", "developer": "gpt-6.2-sol",
               "tester": "gpt-6.2-sol", "reviewer": "gpt-6.2-astra"}
REASONING_EFFORT = "low"


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, stdout=subprocess.PIPE).stdout


def save(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def fingerprint():
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(TOOL.glob("*.py"))}


def prepare(root):
    project = root / "project"
    project.mkdir()
    paths = git(TOOL, "ls-tree", "-r", "--name-only", "-z", SAMPLE_REVISION, "--", "sample-project").split(b"\0")
    for item in filter(None, paths):
        name = item.decode()
        destination = project / Path(name).relative_to("sample-project")
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(git(TOOL, "show", f"{SAMPLE_REVISION}:{name}"))
    (project / "integration").mkdir()
    shutil.copyfile(EXAMPLE / "test_delivery.py", project / "integration/test_delivery.py")
    git(project, "init", "-q", "--template=")
    git(project, "add", "--", ".")
    git(project, "-c", "user.name=Polyflow Example", "-c", "user.email=polyflow@example.invalid",
        "-c", "commit.gpgSign=false", "commit", "-qm", "Freeze shipping baseline and integration acceptance")
    return project, git(project, "rev-parse", "HEAD").decode().strip()


def run(root):
    if root.is_relative_to(TOOL):
        raise ValueError("Use a new directory outside the tool repository.")
    root.mkdir(mode=0o700)
    project, base = prepare(root)
    state = root / "state"
    env = {**os.environ, "POLYFLOW_STATE": str(state), "POLYFLOW_CODEX_REASONING_EFFORT": REASONING_EFFORT,
           "POLYFLOW_CODEX_TURN_TIMEOUT_SECONDS": "300"}
    tool = fingerprint()
    save(root / "manifest.json", {"tool_parent": git(TOOL, "rev-parse", "HEAD").decode().strip(),
                                  "tool_files": tool, "base_commit": base, "models": ROLE_MODELS,
                                  "reasoning_effort": REASONING_EFFORT, "rework_limit": 0})
    subprocess.run([sys.executable, "-B", str(TOOL / "manage.py"), "init", "--workspace", str(project)],
                   env=env, check=True, stdout=subprocess.DEVNULL)
    title = (EXAMPLE / "request.txt").read_text(encoding="utf-8").strip()
    with subprocess.Popen([sys.executable, "-IB", str(TOOL / "server.py")], env=env,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8") as proc:
        seq = 0

        def rpc(method, params):
            nonlocal seq
            seq += 1
            proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": seq, "method": method, "params": params},
                                        ensure_ascii=False) + "\n")
            proc.stdin.flush()
            reply = json.loads(proc.stdout.readline())
            if "error" in reply or reply["id"] != seq:
                raise RuntimeError(reply)
            return reply["result"]

        def call(name, **arguments):
            response = rpc("tools/call", {"name": name, "arguments": arguments})
            if response.get("isError"):
                raise RuntimeError(response["content"][0]["text"])
            return json.loads(response["content"][0]["text"])

        try:
            rpc("initialize", {"protocolVersion": "2025-03-26", "capabilities": {},
                               "clientInfo": {"name": "Polyflow matched example", "version": "1"}})
            expected = {role: {"backend": "codex", "model": model} for role, model in ROLE_MODELS.items()}
            if call("get_roles")["roles"] != expected:
                call("set_roles", roles=expected)
            for name, workers in (("serial", 1), ("parallel", 2)):
                if fingerprint() != tool or git(project, "rev-parse", "HEAD").decode().strip() != base:
                    raise RuntimeError("Tool or project baseline drift between jobs.")
                initial = call("start_job", title=title, subtask_concurrency=workers, request_id=name)
                run_id = initial["run_id"]
                save(root / f"{name}-job.json", initial)
                print(name, run_id, flush=True)
                while True:
                    status = call("status", run_id=run_id, wait_seconds=10)
                    if status["state"] != "running":
                        save(root / f"{name}-status.json", status)
                        save(root / f"{name}-usage.json", call("get_usage", run_id=run_id))
                        print(name, status["state"], status.get("result", {}).get("status"), flush=True)
                        break
            if fingerprint() != tool:
                raise RuntimeError("Tool source changed during the benchmark.")
        finally:
            proc.stdin.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    run(parser.parse_args().output.resolve())
