"""Exercise the Skill and both CLI routes with a synthetic public job status."""
from contextlib import redirect_stderr, redirect_stdout
import fcntl
from io import StringIO
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import call, patch
from uuid import uuid4

import chat_session
import manage
import server
from skills.polyflow.scripts import polyflow as skill


class CoordinatorRouteTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.identity = str(uuid4())
        self.run_id = str(uuid4())
        self.enterContext(patch.dict(os.environ, CODEX_THREAD_ID=self.identity, POLYFLOW_SKILL_HOME=str(self.root)))
        self.ref, self.workspace, self.state, _ = skill.project(self.root, self.identity, None)
        skill.write_json(self.root / "current.json", dict(version="0.2.2", sha256="a"*64))
        skill.write_json(self.ref, dict(workspace=str(self.workspace)))
        skill.write_json(self.state / "config.json", dict(workspace=str(self.workspace)))
        self.enterContext(patch.object(manage, "runtime_version", return_value="0.2.2"))
        self.enterContext(patch.object(skill, "cli", self.cli))
        self.start = self.enterContext(patch.object(server, "start_job", side_effect=AssertionError("new job")))
        self.status = self.enterContext(patch.object(server, "status", return_value=dict(
            state="finished", workflow="feature", handoff=dict(reply="协调者超时，自动重试已耗尽。"),
            coordinator_attempt=1, can_resume_coordinator=True)))
        self.resume = self.enterContext(patch.object(server, "resume_coordinator", autospec=True,
            return_value=dict(run_id=self.run_id, state="running")))
        chat_session.control("chat_on", self.state, self.identity, None)
        chat_session.dispatch_job(self.state, self.identity, None, {}, lambda: dict(run_id=self.run_id))
        self.command = ("resume-coordinator", "--run-id", self.run_id, "--expected-attempt", "1")

    def tearDown(self):
        self.start.assert_not_called()

    @staticmethod
    def cli(runtime, *args, timeout=None):
        # Run the real argument parser and chat lock in-process so the server can be observed.
        output, errors = StringIO(), StringIO()
        with patch.object(sys, "argv", ["manage.py", *map(str, args)]), redirect_stdout(output), redirect_stderr(errors):
            try:
                manage.main()
            except SystemExit:
                raise ValueError(errors.getvalue()) from None
        return output.getvalue()

    def helper(self, *args, ok=True):
        output = StringIO()
        with patch.object(sys, "argv", ["polyflow.py", *args]), redirect_stdout(output):
            self.assertEqual(skill.main(), 0 if ok else 1, output.getvalue())
        return json.loads(output.getvalue())

    def test_status_is_read_only_and_replays_keep_the_displayed_round(self):
        shown = self.helper("status")
        self.assertEqual(shown["run_id"], self.run_id)
        self.assertTrue(shown["can_resume_coordinator"])
        self.assertEqual(shown["coordinator_attempt"], 1)
        self.assertIn("确认在原单重试协调者", shown["reply"])
        self.assertIn("自动重试已耗尽", shown["reply"])
        self.assertEqual(self.helper("wait", "--run-id", self.run_id), shown)
        self.resume.assert_not_called()
        self.assertEqual(self.helper(*self.command)["run_id"], self.run_id)
        self.status.return_value.update(coordinator_attempt=2, can_resume_coordinator=False)
        self.assertNotIn("重试协调者", self.helper("status")["reply"])
        self.assertEqual(self.helper(*self.command)["run_id"], self.run_id)
        self.assertEqual(self.resume.call_args_list, [call(self.run_id, 1)] * 2)

    def test_rebinding_to_another_job_at_the_same_round_invalidates_old_confirmation(self):
        shown = self.helper("status")
        other = str(uuid4())
        chat_session.dispatch_job(self.state, self.identity, None, {}, lambda: dict(run_id=other))
        current = self.helper("status")
        self.assertEqual(shown["coordinator_attempt"], current["coordinator_attempt"])
        self.assertNotEqual(shown["run_id"], current["run_id"])
        self.assertIn("不一致", self.helper(*self.command, ok=False)["error"])
        self.resume.assert_not_called()
        self.assertEqual(self.helper("status")["run_id"], other)
        self.resume.return_value["run_id"] = other
        confirmed = self.helper("resume-coordinator", "--run-id", other, "--expected-attempt", "1")
        self.assertEqual(confirmed["run_id"], other)
        self.resume.assert_called_once_with(other, 1)

    def test_binding_and_dispatch_mode_stay_locked_during_resume(self):
        chat_lock = self.state / "chats" / (self.identity + ".lock")
        def consume(run_id, expected_attempt):
            for path in (chat_lock, self.root / "install.lock"):
                with path.open("rb") as competing_writer, self.assertRaises(BlockingIOError):
                    fcntl.flock(competing_writer, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return dict(run_id=run_id, state="running")
        self.resume.side_effect = consume
        self.assertEqual(self.helper(*self.command)["run_id"], self.run_id)
        self.resume.assert_called_once_with(self.run_id, 1)

    def test_skill_rejects_another_jobs_receipt(self):
        self.resume.return_value["run_id"] = str(uuid4())
        self.assertIn("回执的工单号", self.helper(*self.command, ok=False)["error"])
        self.resume.assert_called_once_with(self.run_id, 1)

    def test_disabled_unbound_other_chat_and_preview_cannot_resume(self):
        self.helper("off")
        self.assertIn("已关闭", self.helper(*self.command, ok=False)["error"])
        self.assertNotIn("重试协调者", self.helper("status")["reply"])
        chat_session.control("chat_on", self.state, self.identity, None)
        skill.write_json(self.ref, dict(workspace=str(self.workspace), preview_only=True))
        self.assertIn("只读", self.helper(*self.command, ok=False)["error"])
        self.assertNotIn("重试协调者", self.helper("status")["reply"])
        other = str(uuid4())
        with patch.dict(os.environ, CODEX_THREAD_ID=other):
            self.assertIn("没有已安装且绑定", self.helper(*self.command, ok=False)["error"])
            skill.write_json(self.root / "chats" / (other + ".json"), dict(workspace=str(self.workspace)))
            chat_session.control("chat_on", self.state, other, None)
            self.assertIn("没有绑定工单", self.helper(*self.command, ok=False)["error"])
        self.resume.assert_not_called()

    def test_chat_rejects_overrides_and_ambiguous_rounds(self):
        command = self.command
        for args in ((command[0],), (command[0], *command[-2:]), command[:-2],
                     (*command, "--run-id", self.run_id), (*command, "--title", "new"),
                     (*command, "--expected-attempt", "2"), (*command[:-1], "0"), (*command[:-1], "-1")):
            with self.subTest(args=args), self.assertRaises(ValueError):
                self.cli(None, "--state", self.state, "chat", *args)
        self.helper(*command, "--expected-attempt", "2", ok=False)
        self.helper(*command, "--run-id", self.run_id, ok=False)
        self.helper(*command[:-1], "0", ok=False)
        self.resume.assert_not_called()

    def test_runtime_refusal_stays_on_original_job_without_an_automatic_retry(self):
        self.resume.side_effect = ValueError("原单报告或项目基线已变化。")
        self.assertIn("基线已变化", self.helper(*self.command, ok=False)["error"])
        self.resume.assert_called_once_with(self.run_id, 1)
        self.assertEqual(self.helper("status")["run_id"], self.run_id)

    def test_direct_cli_uses_explicit_job_and_exactly_one_positive_round(self):
        args = ("--state", self.state, "resume-coordinator", str(uuid4()))
        for flags in ((), ("--expected-attempt", "0"), ("--expected-attempt", "1", "--expected-attempt", "2")):
            with self.subTest(flags=flags), self.assertRaises(ValueError):
                self.cli(None, *args, *flags)
        self.resume.assert_not_called()
        self.resume.return_value["run_id"] = args[-1]
        with patch.dict(os.environ, CODEX_THREAD_ID=""):
            direct = json.loads(self.cli(None, *args, "--expected-attempt", "3"))
        self.assertEqual(direct["run_id"], args[-1])
        self.resume.assert_called_once_with(args[-1], expected_attempt=3)
        self.assertEqual(self.helper("status")["run_id"], self.run_id)


if __name__ == "__main__":
    unittest.main()
