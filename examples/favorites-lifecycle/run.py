"""Drive one ordinary Android job through the registered Polyflow MCP service."""
import argparse
import json
import os
from pathlib import Path
import select
import subprocess
import sys
import tempfile
import time
import tomllib
import uuid
import xml.etree.ElementTree as ET

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))

from common import base_of, canonical, git, materialize, read, safe_path, save, sha
from coordinator_strategy import STRATEGIES

REQUEST_ID = "favorites-tab-lifecycle-v1"
TAG = "examples/favorites-lifecycle/v1"
KEYS = ("patch-check", "version-check")
MANUAL_NOTE = "user-note.txt"
IDENTITY = ("-c", "user.name=Polyflow Demo", "-c", "user.email=demo@example.invalid")
STAGES = ("prepare", "start", "wait", "capture", "apply", "release", "preview", "archive", "verify")


def require(value, message):
    if not value:
        raise ValueError(message)


def record(root, key):
    return root / "records" / (key + ".json")


def text_git(repo, *args):
    return git(repo, *args).stdout.decode().strip()


def rpc(root, name, arguments):
    """Initialize a stdio client using the very same project-local console configuration."""
    console = root / "state/console"
    entry = tomllib.loads((console / ".codex/config.toml").read_text())["mcp_servers"]["polyflow"]
    require(Path(entry["command"]).resolve() == Path(sys.executable).resolve()
            and entry["args"] == ["-I", str(ROOT / "server.py")]
            and entry["env"]["POLYFLOW_STATE"] == str(root / "state"), "控制台所属项目或执行程序已变。")
    with subprocess.Popen([entry["command"], *entry["args"]], cwd=console,
                          env={**os.environ, **entry["env"]}, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          encoding="utf-8") as proc:
        def send(message):
            proc.stdin.write(json.dumps({"jsonrpc": "2.0", **message}, ensure_ascii=False) + "\n")
            proc.stdin.flush()

        def receive(identifier):
            if not select.select([proc.stdout], [], [], entry["tool_timeout_sec"] + 5)[0]:
                proc.kill()
                raise TimeoutError("等待 MCP 回执超时。用同一个作业编号接续。")
            packet = json.loads(proc.stdout.readline())
            require(packet.get("id") == identifier and "result" in packet,
                    "MCP 未返回本次请求对应的结果：" + str(packet.get("error", "")))
            return packet["result"]

        try:
            send({"id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25",
                  "capabilities": {}, "clientInfo": {"name": "favorites-lifecycle", "version": "1"}}})
            initialized = receive(1)
            require(initialized["serverInfo"]["name"] == "polyflow", "登记的服务不是 Polyflow。")
            send({"method": "notifications/initialized"})
            send({"id": 2, "method": "tools/call", "params": {"name": name, "arguments": arguments}})
            answer = receive(2)
            body = answer["content"][0]["text"]
            require(not answer.get("isError"), name + "：" + body)
            return json.loads(body)
        finally:
            proc.stdin.close()


def job_id(root):
    return str(uuid.uuid5(uuid.NAMESPACE_URL, "polyflow:" + str(root / "state") + ":" + REQUEST_ID))


def job_path(root):
    return root / "state/jobs" / job_id(root)


def fixture_files(tree):
    files = {}
    for row in git(ROOT, "ls-tree", "-r", "-z", tree).stdout.split(b"\0"):
        if row:
            header, name = row.split(b"\t", 1)
            mode, kind, oid = header.split()
            require(kind == b"blob" and mode in {b"100644", b"100755"}, "示例包含特殊 Git 文件。")
            files[safe_path(name.decode())] = (git(ROOT, "cat-file", "blob", oid.decode()).stdout, mode == b"100755")
    return files


def prepare(root, strategy):
    root.mkdir(parents=True, exist_ok=True)
    request = (HERE / "request.txt").read_text(encoding="utf-8").strip()
    fixture_patch = (HERE / "fixture.patch").read_bytes()
    tree = text_git(ROOT, "rev-parse", "HEAD:examples/favorites/project")
    plan = {"format": "favorites-lifecycle-v1", "root": str(root), "title": request, "files": [],
            "request_id": REQUEST_ID, "run_id": job_id(root), "coordinator_strategy": strategy,
            "fixture_tree": tree, "fixture_patch_sha256": sha(fixture_patch)}
    if record(root, "experiment").exists():
        require(read(record(root, "experiment")) == plan, "已有实验的根目录、题面、策略或工程与参数不符。")
    else:
        require(not any(root.iterdir()), "请选择全新目录，避免接管已有工作。")
        save(record(root, "experiment"), plan)
    repo = root / "project"
    if record(root, "ready").is_file():
        ready = read(record(root, "ready"))
        require(text_git(repo, "rev-parse", ready["base"] + "^{tree}") == ready["tree"], "冻结基线已改变。")
        return ready
    files = fixture_files(tree)
    if not (repo / ".git").exists():
        require(not repo.exists() or not any(repo.iterdir()), "准备阶段的工作区非空。")
        repo.mkdir(exist_ok=True)
        git(repo, "init", "--template=", "-q", "-b", "main")
    if git(repo, "rev-parse", "--verify", "HEAD", check=False).returncode:
        if not text_git(repo, "ls-files"):
            missing = {}
            for name, value in files.items():
                path = repo / name
                if not path.exists() and not path.is_symlink():
                    missing[name] = value
                else:
                    require(path.resolve() == path and path.is_file() and path.read_bytes() == value[0],
                            "准备中断后，已有的示例源码被改动。")
            materialize(repo, missing)
            git(repo, "add", "-f", "--", *files)
        if text_git(repo, "write-tree") == tree:
            git(repo, "apply", "--index", "-", data=fixture_patch)
        require(git(repo, "diff", "--cached", "--binary", "--full-index", tree).stdout == fixture_patch
                and not git(repo, "diff", "--name-only").stdout and not git(repo, "ls-files", "--others", "--exclude-standard").stdout,
                "拟冻结的示例基线含有题面以外的改动。")
        git(repo, *IDENTITY, "commit", "-qm", "Android 收藏入口演示基线")
    base = base_of(repo)
    baseline_tree = text_git(repo, "rev-parse", "HEAD^{tree}")
    expected_diff = git(repo, "diff", "--binary", "--full-index", tree, "HEAD").stdout
    # The source subtree is copied as blobs; its original tree is retained in the index object database.
    require(expected_diff == fixture_patch, "业务基线与冻结的原项目及公开接口补丁不同。")
    require(text_git(repo, "diff", "--name-only", tree, "HEAD") == "app/PUBLIC-API.md",
            "冻结示例仅允许补充公开接口说明。")
    (root / "inputs").mkdir(exist_ok=True)
    args = [sys.executable, "-B", str(ROOT / "manage.py"), "--state", str(root / "state"), "init",
            "--workspace", str(repo), "--input-root", str(root / "inputs"), "--require-red"]
    subprocess.run(args, check=True, capture_output=False)
    selected = rpc(root, "set_coordinator_strategy", {"strategy": strategy})
    require(selected["coordinator_strategy"] == strategy, "主窗口未确认所选协调流程。")
    roles = rpc(root, "get_roles", {})["roles"]
    require(all(role["backend"] == "codex" for role in roles.values()),
            "这个示例需要四个岗位都使用已登录的 Codex，以记录实际模型。")
    ready = {"run_id": job_id(root), "base": base, "tree": baseline_tree, "roles": roles,
             "coordinator_strategy": strategy, "console": str(root / "state/console")}
    save(record(root, "ready"), ready)
    return ready


def start(root):
    plan = read(record(root, "experiment"))
    ready = read(record(root, "ready"))
    args = {"title": (HERE / "request.txt").read_text(encoding="utf-8").strip(), "files": [], "request_id": REQUEST_ID}
    require({key: plan[key] for key in args} == args and plan["run_id"] == job_id(root), "冻结题面或任务编号不同。")
    if record(root, "codex-window").exists():
        window_receipt(root, args)
        response = rpc(root, "status", {"run_id": job_id(root)})
    else:
        if not job_path(root).exists():
            require(rpc(root, "get_roles", {})["roles"] == ready["roles"] and
                    rpc(root, "get_coordinator_strategy", {})["coordinator_strategy"] == ready["coordinator_strategy"]
                    and base_of(root / "project") == ready["base"], "新派单的项目基线或岗位配置与准备阶段不同。")
        response = rpc(root, "start_job", args)
    require(response["run_id"] == plan["run_id"] and response["coordinator_strategy"] == plan["coordinator_strategy"],
            "MCP 返回的任务或派单版本不同。")
    if response["state"] == "archived":
        return response
    request = read(job_path(root) / "request.json")
    require(request["title"] == plan["title"] and request["files"] == [] and "subtasks" not in request
            and request["config"]["workspace"] == str(root / "project") and request["config"]["require_red"] is True
            and request["config"]["roles"] == ready["roles"]
            and request["config"]["coordinator_strategy"] == plan["coordinator_strategy"],
            "派单记录与冻结输入不一致。")
    receipt = {"run_id": response["run_id"], "title": plan["title"], "request_id": REQUEST_ID,
               "coordinator_strategy": response["coordinator_strategy"], "roles": ready["roles"]}
    save(record(root, "dispatch"), receipt)
    return {"state": response["state"], **receipt}


def wait(root, seconds):
    end = time.monotonic() + seconds
    while True:
        result = rpc(root, "status", {"run_id": job_id(root), "wait_seconds": min(15, max(0, int(end - time.monotonic())))})
        if result["state"] == "archived":
            return result
        if result["state"] != "running":
            report = result.get("result", {})
            save(record(root, "terminal"), {"run_id": job_id(root), "state": result["state"],
                 "status": report.get("status"), "stage": report.get("failed_stage"),
                 "reason": report.get("reason") or result.get("error"), "questions": report.get("questions", [])})
            require(result["state"] == "finished" and report.get("status") == "passed",
                    "当前普通作业未通过；保留原始证据：" + str(read(record(root, "terminal"))))
            return read(record(root, "terminal"))
        if time.monotonic() >= end:
            raise TimeoutError("作业仍在运行；再次执行 wait 可继续等待同一单。")


def junit_evidence(out, evidence):
    require(evidence["checks"]["passed"] and evidence["checks"]["require_red"], "Gradle 验收未通过。")
    require([row["task"] for row in evidence["tasks"]] == [":app:testDebugUnitTest"], "没有运行示例的 app 单元测试。")
    phases = {}
    task = evidence["tasks"][0]
    require(task["checks"]["new_test_failed_on_baseline"] and task["checks"]["requested_tests_passed"],
            "未观察到新增用例基线红、候选绿。")
    for phase, expected in (("baseline", "tests_failed"), ("candidate", "passed")):
        execution = task[phase]
        require(execution["status"] == expected and execution["executed"] > 0, "Gradle 原始状态不同。")
        actual = []
        for name, digest in execution["xml_sha256"].items():
            path = out / "android" / safe_path(execution["artifact_dir"]) / safe_path(name)
            raw = path.read_bytes()
            require(path == path.resolve() and sha(raw) == digest, "JUnit XML 的位置或内容不同。")
            for case in ET.fromstring(raw).iter("testcase"):
                state = "passed"
                if case.find("skipped") is not None:
                    state = "skipped"
                elif case.find("failure") is not None or case.find("error") is not None:
                    state = "failed"
                actual.append((case.get("classname"), case.get("name"), state))
        reported = [(case["class_name"], case["method_name"], case["status"]) for case in execution["cases"]]
        skipped = sum(state == "skipped" for _, _, state in actual)
        require(execution["xml_sha256"] and sorted(actual) == sorted(reported)
                and execution["skipped"] == skipped and execution["executed"] == len(actual) - skipped
                and execution["failures"] == sum(state == "failed" for _, _, state in actual),
                "JUnit 实际用例或统计与运行报告不同。")
        phases[phase] = {key: execution[key] for key in ("status", "executed", "failures", "skipped", "cases", "xml_sha256")}
    return {"task": task["task"], "declared_tests": task["checks"]["declared_tests"], **phases}


def model_evidence(report, expected):
    calls = []
    seen = set()
    for call in report["model_calls"]:
        role = call["role"]
        r = call["receipt"]
        require(expected[role] == {"backend": r["backend"], "model": r["model"]}
                and r["backend"] == "codex" and r["role"] == role and r["model_source"] == "thread/start.model"
                and r["environment_access"] is False and r["reachable_mcp_services"] == 0 and not call["foreign_markers"]
                and r["turn_id"] and r["turn_id"] == r["response_id"] and r["thread_id"] and r["thread_id"] not in seen,
                "岗位的真实模型、独立会话或环境隔离回执不符。")
        seen.add(r["thread_id"])
        calls.append({"role": role, "model": r["model"], "backend": r["backend"], "model_source": r["model_source"],
                      "thread_sha256": sha(r["thread_id"].encode()), "turn_sha256": sha(r["turn_id"].encode()),
                      "environment_access": r["environment_access"], "reachable_mcp_services": r["reachable_mcp_services"]})
    acl = report["isolation"]
    require({c["role"] for c in calls} == set(expected) and len(acl) == len(expected) ** 2
            and {(a["reader"], a["owner"]) for a in acl} == {(r, o) for r in expected for o in expected}
            and all(a["allowed"] == (a["reader"] == a["owner"]) for a in acl), "四个岗位或跨岗隔离记录不完整。")
    return calls


def window_receipt(root, expected):
    data = read(record(root, "codex-window"))
    require(data["client"] == "codex exec" and data["tool"] == "polyflow.start_job"
            and data["transport"] == "MCP stdio" and data["arguments"] == expected
            and data["run_id"] == job_id(root) and data["state_on_return"] in {"running", "finished"},
            "Codex 对话中的 MCP 工具或参数与登记工单不同。")
    return data


def entry_receipt(root):
    plan = read(record(root, "experiment"))
    dispatch = read(record(root, "dispatch"))
    expected = {"title": (HERE / "request.txt").read_text(encoding="utf-8").strip(),
                "files": [], "request_id": REQUEST_ID}
    require({key: plan[key] for key in expected} == expected and dispatch["title"] == expected["title"]
            and dispatch["request_id"] == REQUEST_ID and dispatch["run_id"] == plan["run_id"] == job_id(root)
            and dispatch["coordinator_strategy"] == plan["coordinator_strategy"], "冻结题面与同号派单回执不同。")
    receipt = record(root, "codex-window")
    if not receipt.exists():
        return {"client": "example stdio driver", "tool": "polyflow.start_job", "transport": "MCP stdio",
                "arguments_sha256": sha(canonical(expected)), "run_id": job_id(root)}
    data = window_receipt(root, expected)
    return {"client": data["client"], "tool": data["tool"], "transport": data["transport"],
            "arguments_sha256": sha(canonical(expected)), "run_id": job_id(root), "receipt_sha256": sha(canonical(data))}


def identity(path):
    stat = path.stat()
    return {"path": str(path.resolve(strict=True)), "device": stat.st_dev, "inode": stat.st_ino}


def checkout_state(tree):
    inode = tree.stat()
    return {"path": str(tree), "device": inode.st_dev, "inode": inode.st_ino, "head": text_git(tree, "rev-parse", "HEAD"),
            "common_dir": text_git(tree, "rev-parse", "--path-format=absolute", "--git-common-dir"),
            "status": text_git(tree, "status", "--porcelain=v1", "--untracked-files=all")}


def registered_trees(repo):
    records = git(repo, "worktree", "list", "--porcelain", "-z").stdout.decode().split("\0\0")
    rows = {}
    for item in filter(None, records):
        fields = dict(entry.partition(" ")[::2] for entry in item.split("\0") if entry)
        rows[fields["worktree"]] = fields["HEAD"]
    return rows


def create_control(root, base):
    manual = root / "manual-worktree"
    repo = root / "project"
    if not manual.exists():
        git(repo, "worktree", "add", "--detach", "--", str(manual), base)
    require(registered_trees(repo).get(str(manual)) == base, "手工对照树未按基线登记。")
    note = manual / MANUAL_NOTE
    content = "用户手工工作树；本地笔记须在示例归档后原样保留。\n".encode()
    if not note.exists():
        with note.open("xb") as file:
            file.write(content)
    require(not note.is_symlink() and note.read_bytes() == content, "手工对照资料已变化。")
    return {**checkout_state(manual), "note_sha256": sha(content), "note_inode": note.stat().st_ino}


def verify_control(root, saved):
    manual = root / "manual-worktree"
    note = manual / MANUAL_NOTE
    require(note.is_file() and not note.is_symlink() and {**checkout_state(manual),
            "note_sha256": sha(note.read_bytes()), "note_inode": note.stat().st_ino} == saved,
            "手工工作树或其用户笔记发生变化。")


def capture(root):
    ready = read(record(root, "ready"))
    if record(root, "capture").exists():
        return {"status": "already_captured", "record": str(record(root, "capture"))}
    if not record(root, "dispatch").exists() and record(root, "codex-window").exists():
        start(root)
    repo = root / "project"
    job = job_path(root)
    out = job / "artifacts"
    live = rpc(root, "status", {"run_id": job_id(root)})
    require(live["state"] == "finished" and live["result"]["status"] == "passed" and "delivery" in live,
            "只能捕获已通过的普通任务，请先执行 wait。")
    r = live["result"]
    require(r == read(out / "report.json") and live["coordinator_strategy"] == ready["coordinator_strategy"]
            and r["base_commit"] == ready["base"] == base_of(repo) and r["profile"] == "android"
            and r["evidence_passed"] and r["review_passed"], "交付工程、策略或基线不符。")
    for name, digest in r["artifact_sha256"].items():
        require(sha((out / safe_path(name)).read_bytes()) == digest, "验收材料已变化：" + name)
    patch = (out / "change.patch").read_bytes()
    evidence, review, contract = [read(out / name) for name in ("evidence.json", "review.json", "contract.json")]
    from workflow import check_review
    require(sha(patch) == r["patch_sha256"] and sha(canonical(evidence)) == r["evidence_id"]
            and evidence["change_id"] == r["change_id"] == sha(canonical({"base_commit": ready["base"], "patch_sha256": sha(patch)}))
            and r["coordinator_run"]["contract_sha256"] == sha(canonical(contract))
            and check_review(review, contract, r["change_id"], r["evidence_id"]), "规格、补丁、测试和评审未绑定同一版本。")
    checks = junit_evidence(out, evidence)
    calls = model_evidence(r, ready["roles"])
    owned = {}
    for key in KEYS:
        tree = rpc(root, "create_worktree", {"run_id": job_id(root), "key": key})
        path = root / "state/worktrees" / job_id(root) / key
        require(tree == {"run_id": job_id(root), "key": key, "path": str(path), "base_commit": ready["base"]},
                "MCP 登记树回执不同。")
        owned[key] = checkout_state(path)
        require(owned[key]["head"] == ready["base"] and not owned[key]["status"], "登记树不是干净的基线。")
    git(owned[KEYS[0]]["path"], "apply", "--check", "-", data=patch)
    with tempfile.TemporaryDirectory() as temporary:
        git(repo, "clone", "--local", "--no-checkout", "-q", "--", owned[KEYS[1]]["path"], temporary)
        git(temporary, "read-tree", ready["base"])
        git(temporary, "apply", "--cached", "-", data=patch)
        candidate = text_git(temporary, "write-tree")
        for name, digest in r["postimages"].items():
            require(sha(git(temporary, "show", ":" + safe_path(name)).stdout) == digest, "候选文件结果摘要不符。")
    manual = create_control(root, ready["base"])
    require(all(checkout_state(Path(v["path"])) == v for v in owned.values()), "核对交付时登记树被改动。")
    require(set(registered_trees(repo)) == {str(repo), manual["path"], *(v["path"] for v in owned.values())},
            "工作树集合与实验初始登记不符。")
    result = {"run_id": job_id(root), "base": ready["base"], "candidate_tree": candidate,
              "workspace": identity(repo), "git_dir": identity(repo / ".git"), "entry": entry_receipt(root),
              "worktree_checks": {KEYS[0]: {"operation": "git apply --check", "patch_sha256": sha(patch)},
                                  KEYS[1]: {"operation": "reconstruct candidate from frozen worktree HEAD in a temporary clone",
                                            "candidate_tree": candidate, "checked_paths": sorted(r["postimages"])}},
              "changed_sources": r["changed_sources"], "changed_tests": r["changed_tests"], "postimages": r["postimages"],
              "patch_sha256": sha(patch), "change_id": r["change_id"], "evidence_id": r["evidence_id"],
              "artifact_sha256": r["artifact_sha256"], "coordinator_run": r["coordinator_run"], "calls": calls,
              "junit": checks, "review": {"approved": review["approved"], "standards_met": review["standards_met"],
              "checks": review["checks"], "reason": review["reason"]}, "acl": r["isolation"], "owned": owned, "manual": manual,
              "inventory": registered_trees(repo)}
    save(record(root, "capture"), result)
    return {"record": str(record(root, "capture")), "models": len(calls), "tests": checks["candidate"]["executed"],
            "owned_keys": list(owned), "manual_tree": manual["path"]}


def apply(root):
    case = read(record(root, "capture"))
    if record(root, "release").exists():
        raise ValueError("这份补丁已提交发布，请继续执行 preview 或 verify。")
    repo = root / "project"
    require(text_git(repo, "rev-parse", "HEAD") == case["base"], "写回前项目基线已变化。")
    result = rpc(root, "apply_change", {"run_id": job_id(root), "confirmed": True})
    require(result.get("status") in {"applied", "already_applied"} and set(result["files"]) == set(case["postimages"]),
            "写回回执中的状态或路径不符。")
    for name, digest in case["postimages"].items():
        require(sha((repo / safe_path(name)).read_bytes()) == digest, "写回后的字节与交付文件不同。")
    require(not text_git(repo, "diff", "--cached", "--name-only"), "MCP 写回后出现已暂存改动。")
    if not record(root, "apply").exists():
        save(record(root, "apply"), result)
    return result


def release(root):
    case = read(record(root, "capture"))
    read(record(root, "apply"))
    repo = root / "project"
    subject = "发布收藏入口 " + job_id(root)
    oid = text_git(repo, "rev-parse", "HEAD")
    require(text_git(repo, "symbolic-ref", "--short", "HEAD") == "main", "示例发布要求在独立 main 分支。")
    if oid == case["base"]:
        dirty = git(repo, "status", "--porcelain=v1", "-z", "--untracked-files=all").stdout.decode().split("\0")
        names = {line[3:] for line in dirty if line and line[:2] in {" M", "M ", "A ", "??"}}
        require(names == set(case["postimages"]) and len([row for row in dirty if row]) == len(names),
                "发布前的改动与通过验收的文件清单不符。")
        git(repo, "add", "--", *sorted(names))
        require(text_git(repo, "write-tree") == case["candidate_tree"], "拟提交的源码树与测试版本不同。")
        git(repo, *IDENTITY, "commit", "-qm", subject)
        oid = text_git(repo, "rev-parse", "HEAD")
    require(text_git(repo, "rev-list", "--parents", "-n", "1", oid).split() == [oid, case["base"]]
            and text_git(repo, "rev-parse", oid + "^{tree}") == case["candidate_tree"]
            and text_git(repo, "log", "-1", "--format=%s", oid) == subject and base_of(repo) == oid,
            "Git 发布提交的父版本、树或所属作业不符。")
    ref = "refs/tags/" + TAG
    evidence_line = "Polyflow-Evidence-SHA256: " + sha(canonical(case))
    if git(repo, "show-ref", "--verify", "--quiet", ref, check=False).returncode:
        git(repo, *IDENTITY, "tag", "-a", TAG, oid, "-m", subject, "-m", evidence_line)
    require(text_git(repo, "cat-file", "-t", ref) == "tag" and text_git(repo, "rev-parse", ref + "^{commit}") == oid
            and text_git(repo, "for-each-ref", "--format=%(contents:subject)", ref) == subject
            and text_git(repo, "for-each-ref", "--format=%(contents:body)", ref) == evidence_line,
            "发布标签已指向其他作业。")
    result = {"run_id": job_id(root), "parent": case["base"], "commit": oid, "tree": case["candidate_tree"],
              "tag": TAG, "tag_object": text_git(repo, "rev-parse", ref), "branch": "main"}
    save(record(root, "release"), result)
    return result


def inventory(job):
    entries = {}
    for path in sorted(job.rglob("*")):
        require(not path.is_symlink() and (path.is_file() or path.is_dir()), "作业中出现特殊路径。")
        if path.is_file():
            entries[str(path.relative_to(job))] = {"sha256": sha(path.read_bytes()), "bytes": path.stat().st_size}
    return entries


def preview(root):
    released = read(record(root, "release"))
    case = read(record(root, "capture"))
    job, repo = job_path(root), root / "project"
    verify_control(root, case["manual"])
    before = inventory(job)
    trees = registered_trees(repo)
    require(all(checkout_state(Path(v["path"])) == v for v in case["owned"].values()), "登记树状态已改变。")
    response = rpc(root, "archive_job", {"run_id": job_id(root), "revision": TAG})
    require(response["state"] == "archive_preview" and response["release_commit"] == released["commit"]
            and response["file_count"] == len(before) and response["byte_count"] == sum(entry["bytes"] for entry in before.values())
            and set(response["files"]) == set(before), "预览的文件范围、数量或发布版本不同。")
    require({(w["key"], w["path"], w["action"]) for w in response["worktrees"]} ==
            {(key, w["path"], "remove") for key, w in case["owned"].items()}, "预览未精确选中两棵已登记干净工作树。")
    require(inventory(job) == before and registered_trees(repo) == trees
            and all(checkout_state(Path(v["path"])) == v for v in case["owned"].values()),
            "归档预览改变了作业材料或工作树。")
    verify_control(root, case["manual"])
    save(record(root, "preview"), {"response": response, "files_before": before, "trees_before": trees})
    return {"state": response["state"], "commit": response["release_commit"], "files": response["file_count"],
            "bytes": response["byte_count"], "worktrees": response["worktrees"], "preview_changed_resources": False}


def archive(root):
    before = read(record(root, "preview"))
    released = read(record(root, "release"))
    case = read(record(root, "capture"))
    job = job_path(root)
    current = rpc(root, "status", {"run_id": job_id(root)})
    if current["state"] == "finished":
        require(inventory(job) == before["files_before"] and
                all(checkout_state(Path(v["path"])) == v for v in case["owned"].values()), "预览后材料发生变化。")
    require(current["state"] in {"finished", "archiving", "archived"}, "作业不处于可归档状态。")
    verify_control(root, case["manual"])
    result = rpc(root, "archive_job", {"run_id": job_id(root), "revision": released["commit"], "confirmed": True})
    require(result["state"] == "archived" and result["release_commit"] == released["commit"],
            "归档未完成；查看作业状态后用同一发布提交接续。")
    if "worktrees" in result:
        require({(row["key"], row["path"]) for row in result["worktrees"]} == {(k, v["path"]) for k, v in case["owned"].items()}
                and all(row["action"] in {"removed", "absent"} for row in result["worktrees"]),
                "清理回执没有对应到两棵已登记工作树。")
    if not record(root, "archive").exists():
        save(record(root, "archive"), result)
    summary = archived_state(root)
    if not record(root, "verified").exists():
        save(record(root, "verified"), summary)
    return verify(root)


def archived_state(root):
    released = read(record(root, "release"))
    case = read(record(root, "capture"))
    before = read(record(root, "preview"))
    confirmation = read(record(root, "archive"))
    job, repo = job_path(root), root / "project"
    current = rpc(root, "status", {"run_id": job_id(root)})
    require(identity(repo) == case["workspace"] and identity(repo / ".git") == case["git_dir"]
            and entry_receipt(root) == case["entry"], "主工作区、Git 管理目录或项目派单回执已改变。")
    require(current["state"] == confirmation["state"] == "archived"
            and current["run_id"] == case["run_id"] == job_id(root)
            and current["release_commit"] == confirmation["release_commit"] == released["commit"]
            and current["file_count"] == len(before["files_before"]) == confirmation["file_count"]
            and current["byte_count"] == sum(x["bytes"] for x in before["files_before"].values()) == confirmation["byte_count"]
            and current["worktree_count"] == len(case["owned"])
            and current["coordinator_strategy"] == case["coordinator_run"]["strategy"],
            "同号 MCP 状态与发布归档记录不同。")
    require({p.name for p in job.iterdir()} == {"archive.json"}, "归档后作业目录仍有过程材料。")
    index = read(job / "archive.json")
    from archive_job import request_fingerprint
    args = read(record(root, "experiment"))
    request_sha = request_fingerprint(args["title"], args["files"], read(root / "state/config.json"))
    require(index["phase"] == "archived" and index["run_id"] == current["run_id"]
            and index["release_commit"] == current["release_commit"] and index["request_sha256"] == request_sha,
            "本地精简归档索引与 MCP 状态不符。")
    verify_control(root, case["manual"])
    require(not (root / "state/worktrees" / job_id(root)).exists() and all(not Path(v["path"]).exists() for v in case["owned"].values())
            and registered_trees(repo) == {str(repo): released["commit"], case["manual"]["path"]: case["manual"]["head"]},
            "登记树未移除，或手工工作树登记发生变化。")
    require(text_git(repo, "rev-parse", "refs/tags/" + TAG) == released["tag_object"]
            and text_git(repo, "cat-file", "-t", TAG) == "tag"
            and text_git(repo, "for-each-ref", "--format=%(contents:body)", "refs/tags/" + TAG)
            == "Polyflow-Evidence-SHA256: " + sha(canonical(case))
            and text_git(repo, "rev-parse", TAG + "^{commit}") == base_of(repo) == released["commit"]
            and text_git(repo, "rev-parse", TAG + "^{tree}") == case["candidate_tree"]
            and text_git(repo, "rev-list", "--parents", "-n", "1", TAG).split() == [released["commit"], case["base"]],
            "发布标签、当前项目或已测源码树发生变化。")
    for name, digest in case["postimages"].items():
        require(sha(git(repo, "show", TAG + ":" + safe_path(name)).stdout) == digest, "发布文件与验收内容不符。")
    summary = {"status": "verified", "run_id": job_id(root), "release_commit": released["commit"], "tag": TAG,
               "tag_object": released["tag_object"], "candidate_tree": case["candidate_tree"], "state": current["state"],
               "removed_files": current["file_count"], "removed_bytes": current["byte_count"], "owned_worktrees_removed": sorted(case["owned"]),
               "manual_worktree_and_note_preserved": True, "remaining_job_files": ["archive.json"],
               "coordinator_strategy": current["coordinator_strategy"], "tests": case["junit"]["candidate"]["executed"],
               "evidence_id": case["evidence_id"], "patch_sha256": case["patch_sha256"],
               "entry": case["entry"], "capture_sha256": sha(canonical(case))}
    return summary


def verify(root):
    summary = archived_state(root)
    require(read(record(root, "verified")) == summary, "独立复核与归档完成时保存的摘要不同。")
    return summary



def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=STAGES)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--strategy", choices=list(STRATEGIES), default="extract-check-v1", help="prepare 时选择")
    parser.add_argument("--timeout", type=int, default=900, help="wait 阶段等待秒数")
    parser.add_argument("--confirmed", action="store_true", help="显式确认写回或按预览归档")
    args = parser.parse_args()
    if args.stage in {"apply", "archive"}:
        require(args.confirmed, "此步骤需要 --confirmed。")
    root = args.output.expanduser().resolve()
    require(not root.is_relative_to(ROOT) and not ROOT.is_relative_to(root), "实验目录须独立于 Polyflow 源码。")
    if args.stage == "prepare":
        result = prepare(root, args.strategy)
    else:
        meta = read(record(root, "experiment"))
        require(meta["root"] == str(root) and meta["run_id"] == job_id(root), "作业目录身份不符。")
        result = wait(root, args.timeout) if args.stage == "wait" else globals()[args.stage](root)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
