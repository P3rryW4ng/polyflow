"""Query synthetic jobs through an installed kit and its generated console."""
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import tomllib
import unittest
import uuid

from common import save
from job_usage import JobMeter, initial
from macos.build_launcher import KIT_FILES, PROJECT, copy_source


CATALOG = {"codex": {"installed": True, "catalog_status": "ok", "isolation_status": "checked",
                     "isolated_auth_status": "signed_in", "models": [{"id": "demo", "kind": "model"}]}}


def run(*args, cwd=None, env=None, input=None):
    return subprocess.check_output(args, cwd=cwd, env=env, input=input, text=True, timeout=15)


def git(repo, *args):
    return run("git", "-C", repo, "-c", "user.name=Synthetic", "-c",
               "user.email=synthetic@example.invalid", *args).strip()


class Fixture:
    def __init__(self, root):
        self.root = root
        self.kit = root / "Polyflow"
        for name in KIT_FILES:
            copy_source(PROJECT / name, self.kit / name)
        self.original = root / "synthetic-original"
        self.original.mkdir()
        git(self.original, "init", "-q", "--template=")
        self.base = self.commit(self.original, "base")

    def commit(self, repo, content):
        (repo / "example.txt").write_text(content + "\n")
        git(repo, "add", "--", "example.txt")
        git(repo, "commit", "-qm", content)
        return git(repo, "rev-parse", "HEAD")

    def console(self, number, mode):
        run_id = str(uuid.UUID(int=number))
        root = self.root / mode
        root.mkdir()
        state = root / "state"
        candidate_copy = root / "candidate-copy"
        target = root / "writeback-target"
        for repo in (candidate_copy, target):
            run("git", "clone", "-q", "--no-local", self.original, repo)
        inputs = root / "inputs"
        inputs.mkdir()
        env = dict(os.environ, POLYFLOW_STATE=str(state))
        setup = (
            "import sys; from unittest.mock import patch; "
            "sys.path.insert(0, sys.argv[1]); import manage; "
            f"patch.object(manage.server, 'list_models', return_value={CATALOG!r}).start(); "
            "manage.init(workspace=sys.argv[2], input_root=sys.argv[3], writeback_copy=sys.argv[4])"
        )
        run(sys.executable, "-I", "-c", setup, self.kit, candidate_copy, inputs, target, env=env)
        config = json.loads((state / "config.json").read_text())
        config["android_product_scope"] = True
        save(state / "config.json", config)
        job = state / "jobs" / run_id
        save(job / "request.json", {"title": "合成验收请求", "files": [], "config": config})
        status = {"run_id": run_id, "state": "finished",
                  "result": {"status": "ready_for_baseline", "base_commit": self.base}}
        if mode == "legacy":
            status["handoff"] = {"reply": "旧的缓存答复"}
            status["candidate_commit"] = "0" * 40
        save(job / "status.json", status)
        artifacts = job / "artifacts"
        binding = {"run_id": run_id, "base_commit": self.base}
        if mode == "baseline":
            save(artifacts / "android-baseline-checkpoint.json",
                 {**binding, "phase": "baseline_satisfies_requirement"})
        if mode in ("approved", "stale", "dirty", "foreign", "missing-review"):
            reviewed = self.commit(candidate_copy, "reviewed change")
            receipt = {**binding, "status": "awaiting_writeback_confirmation", "candidate_commit": reviewed,
                       "writeback": "not_applied", "verification": {"review": {"approved": True, "commit": reviewed}}}
            if mode == "foreign":
                receipt["run_id"] = str(uuid.UUID(int=999))
            if mode == "missing-review":
                receipt["verification"] = {}
            save(artifacts / "delivery/product-status.json", receipt)
            if mode == "stale":
                self.commit(candidate_copy, "unreviewed change")
            if mode == "dirty":
                (candidate_copy / "new-file.txt").write_text("unreviewed\n")
        return state / "console", run_id, candidate_copy, target

    def cli(self, console, run_id):
        return json.loads(run(sys.executable, self.kit / "manage.py", "--state", console.parent, "status", run_id,
                              cwd=console))

    def mcp(self, console, run_id):
        config = tomllib.loads((console / ".codex/config.toml").read_text())["mcp_servers"]["polyflow"]
        call = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                "params": {"name": "status", "arguments": {"run_id": run_id}}}
        reply = run(config["command"], *config["args"], cwd=console, env={**os.environ, **config["env"]},
                    input=json.dumps(call) + "\n")
        return json.loads(json.loads(reply)["result"]["content"][0]["text"])


class StatusHandoffTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.fixture = Fixture(Path(scratch.name).resolve())

    def query(self, number, mode):
        console, run_id, copy, target = self.fixture.console(number, mode)
        rules = (console / "AGENTS.md").read_text()
        self.assertIn("`polyflow.status(run_id)`", rules)
        self.assertIn("首轮开头原样显示 `handoff.reply`", rules)
        mcp = self.fixture.mcp(console, run_id)
        cli = self.fixture.cli(console, run_id)
        self.assertEqual(mcp["handoff"], cli["handoff"])
        self.assertEqual(cli["result"]["status"], "ready_for_baseline")
        self.assertEqual(git(target, "rev-parse", "HEAD"), self.fixture.base)
        self.assertEqual(git(target, "status", "--porcelain"), "")
        self.assertEqual(git(self.fixture.original, "rev-parse", "HEAD"), self.fixture.base)
        self.assertEqual(git(self.fixture.original, "status", "--porcelain"), "")
        return cli["handoff"], copy, target

    def test_baseline_satisfied_takes_precedence_and_has_no_candidate(self):
        handoff, _, _ = self.query(1, "baseline")
        self.assertEqual(handoff["phase"], "baseline_satisfies_requirement")
        self.assertIsNone(handoff["candidate_commit"])
        self.assertTrue(handoff["reply"].startswith("原版已满足，本单没有生成代码改动\n"))
        self.assertIn("原工作区写回：未写回（无代码改动）", handoff["reply"])

    def test_approval_for_the_live_candidate_takes_precedence(self):
        handoff, copy, target = self.query(2, "approved")
        self.assertEqual(handoff["phase"], "awaiting_writeback_confirmation")
        self.assertEqual(handoff["candidate_commit"], git(copy, "rev-parse", "HEAD"))
        self.assertEqual(handoff["review_commit"], handoff["candidate_commit"])
        self.assertEqual(handoff["writeback_target"], str(target))
        self.assertTrue(handoff["reply"].startswith("副本中的代码已修改，终审通过，待确认写回\n"))
        self.assertIn(f"代码保存位置：独立副本 {copy}\n原工作区写回：未写回", handoff["reply"])

    def test_old_review_does_not_authorize_advanced_or_dirty_checkout(self):
        for number, mode in ((3, "stale"), (4, "dirty")):
            with self.subTest(mode=mode):
                handoff, copy, _ = self.query(number, mode)
                self.assertEqual(handoff["phase"], "needs_revalidation")
                self.assertEqual(handoff["candidate_commit"], git(copy, "rev-parse", "HEAD"))
                self.assertEqual(handoff["review_commit"], git(copy, "rev-parse", "HEAD^" if mode == "stale" else "HEAD"))
                self.assertTrue(handoff["reply"].startswith("当前候选待重新验收\n"))
                self.assertNotIn("待确认写回", handoff["reply"])

    def test_missing_or_foreign_receipts_leave_fields_unknown(self):
        for number, mode in ((5, "legacy"), (6, "foreign"), (7, "missing-review")):
            with self.subTest(mode=mode):
                handoff, _, _ = self.query(number, mode)
                self.assertIn("终审提交：未知", handoff["reply"])
                self.assertNotEqual(handoff["phase"], "awaiting_writeback_confirmation")
                if mode != "missing-review":
                    self.assertIn("代码保存位置：未知\n原工作区写回：未知", handoff["reply"])
                    self.assertIsNone(handoff["candidate_commit"])

    def test_current_roles_follow_open_calls_in_the_status_snapshot(self):
        console, run_id, _, _ = self.fixture.console(8, "running")
        job = console.parent / "jobs" / run_id
        path = job / "status.json"
        record = {"run_id": run_id, "state": "running"}
        with (job / "active.lock").open("w") as active:
            fcntl.flock(active, fcntl.LOCK_EX)
            save(path, record)
            self.assertIsNone(self.fixture.mcp(console, run_id)["active_roles"])
            record["_meter"] = initial()
            meter = JobMeter(record["_meter"], lambda: save(path, record))
            coordinator = meter.begin("coordinator", None)
            meter.end(coordinator, None, "succeeded")
            self.assertEqual(self.fixture.cli(console, run_id)["active_roles"], [])
            developer = meter.begin("developer", None, scope="A")
            meter.begin("developer", None, scope="B")
            tester = meter.begin("tester", None, scope="A")
            self.assertEqual(self.fixture.mcp(console, run_id)["active_roles"], ["developer", "tester"])
            meter.end(developer, None, "succeeded")
            meter.end(tester, None, "succeeded")
            self.assertEqual(self.fixture.cli(console, run_id)["active_roles"], ["developer"])
        # The remaining open call can no longer be in progress after the worker exits.
        stopped = self.fixture.mcp(console, run_id)
        self.assertEqual((stopped["state"], stopped["active_roles"]), ("failed", []))


if __name__ == "__main__":
    unittest.main()
