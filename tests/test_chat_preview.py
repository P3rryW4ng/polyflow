"""Preview confirmation must remain scoped to the current, enabled ordinary chat."""
import fcntl
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from uuid import uuid4

import chat_session


class ChatPreviewTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.state = Path(folder).resolve()
        self.identity = str(uuid4())
        self.run_id = str(uuid4())
        self.preview_id = "ab"*32
        chat_session.control("chat_on", self.state, self.identity, None)
        chat_session.dispatch_job(self.state, self.identity, None, {}, lambda: {"run_id": self.run_id})

    def test_binding_cannot_change_during_preview_confirmation_or_copy_actions(self):
        lock = self.state / "chats" / (self.identity + ".lock")
        with lock.open("rb") as competing_writer:
            def consume(*args):
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(competing_writer, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return args

            for action, credentials in ((chat_session.confirm_bound_preview, (self.preview_id,)),
                                        (chat_session.preview_bound_copy, ()),
                                        (chat_session.confirm_bound_copy, ("cf"*32,)),
                                        (chat_session.retry_bound_copy, ("cf"*32, 2))):
                with self.subTest(action=action.__name__):
                    result = action(self.state, self.identity, self.run_id, *credentials, consume)
                    self.assertEqual(result, (self.run_id, *credentials))
            fcntl.flock(competing_writer, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_retry_requires_exact_approval_and_positive_attempt(self):
        bound = (self.state, self.identity, self.run_id)
        approval = "ab"*32
        for bad in (None, False, True, 0, -1, 1.0, "1"):
            with self.subTest(attempt=bad), self.assertRaisesRegex(ValueError, "正整数"):
                chat_session.retry_bound_copy(*bound, approval, bad, self.fail)
        for bad in (None, approval.upper(), approval[:-1], approval + "0", "g"*64):
            with self.subTest(approval=bad), self.assertRaisesRegex(ValueError, "approval_id"):
                chat_session.retry_bound_copy(*bound, bad, 2, self.fail)

    def test_console_and_unresolved_previews_do_not_offer_confirmation(self):
        handoff = dict(reply="预览结果", can_confirm_preview=True, preview_id=self.preview_id)

        def status(run_id):
            return dict(run_id=run_id, state="finished", workflow="impact-preview", handoff=handoff)

        query = ("chat_status", self.state, self.identity, status)
        console = chat_session.control(*query)
        self.assertNotIn("确认按这份预览继续开发", console["reply"])
        handoff = dict(reply="无法确认调用方", can_confirm_preview=False)
        unavailable = chat_session.control(*query, allow_preview_confirmation=True)
        self.assertIn("无法确认调用方", unavailable["reply"])
        self.assertNotIn("确认按这份预览继续开发", unavailable["reply"])

    def test_runtime_rejects_partial_duplicate_or_mixed_confirmation_flags(self):
        (self.state / "config.json").write_text("{}")
        cli = Path(chat_session.__file__).with_name("manage.py")
        command = [sys.executable, "-B", "-I", cli, "--state", self.state, "chat"]
        env = dict(os.environ, CODEX_THREAD_ID=self.identity)
        confirm = ("confirm-preview", "--run-id", self.run_id, "--preview-id", self.preview_id)
        view = ("preview-copy", "--run-id", self.run_id)
        copy = ("confirm-copy", "--run-id", self.run_id, "--approval-id", "fa"*32)
        retry = ("retry-copy", *copy[1:], "--expected-attempt", "1")
        for args, reason in (
                (confirm[:-2], "各提供一次"),
                ((confirm[0], *confirm[-2:]), "各提供一次"),
                ((*confirm, "--run-id", self.run_id), "各提供一次"),
                ((*confirm, "--preview-id", self.preview_id), "各提供一次"),
                ((*confirm, "--workflow", "feature"), "只有派单"),
                ((*confirm, *copy[-2:]), "只有确认写回副本"),
                ((view[0],), "提供一次"),
                ((*view, *view[1:]), "提供一次"),
                ((*view, *copy[-2:]), "只有确认写回副本"),
                ((*view, *confirm[-2:]), "只有确认预览"),
                (copy[:-2], "各提供一次"),
                ((copy[0], *copy[-2:]), "各提供一次"),
                ((*copy, *copy[-2:]), "各提供一次"),
                ((*copy, *view[1:]), "各提供一次"),
                ((*copy, *confirm[-2:]), "只有确认预览"),
                ((*copy, "--file", "new.md"), "只有派单"),
                ((*copy, "--expected-attempt", "1"), "只有 Android"),
                (retry[:-2], "提供一次 --expected-attempt"),
                ((retry[0], *retry[3:]), "各提供一次"),
                ((*retry[:3], *retry[5:]), "各提供一次"),
                ((*retry, *retry[-2:]), "只能提供一次"),
                ((*retry, *view[1:]), "各提供一次"),
                ((*retry, *copy[-2:]), "各提供一次"),
                ((*retry, *confirm[-2:]), "只有确认预览"),
                ((*retry, "--workflow", "feature"), "只有派单"),
                ((*retry, "--question-id", "answer"), "只有答复"),
                (("status", *copy[1:]), "只有确认写回副本"),
                (("start", *confirm[1:]), "只有确认预览"),
                (("status", *confirm[1:]), "只有确认预览")):
            with self.subTest(args=args):
                result = subprocess.run([*command, *args], env=env, capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, 1)
                self.assertIn(reason, result.stderr)
