"""Offline cross-module entry dispatch on a synthetic job, no Android workspace."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
import fcntl
from io import StringIO
import json
import sys
import unittest
from unittest.mock import Mock, patch

import lifecycle
import manage
import server

if __package__:
    from . import test_android_batch_resume as batch
else:
    import test_android_batch_resume as batch

KEY = "8" * 64
BASE = batch.BASE


class EntryResumeTests(unittest.TestCase):
    def setUp(self):
        # Run the real preceding dispatch, stubbing only engines and process creation.
        self.base = batch.BatchResumeTests()
        self.addCleanup(self.base.doCleanups)
        self.base.setUp()
        self.addCleanup(self.base.tearDown)
        self.base.confirm()
        self.base.finish()
        self.launch = self.base.launch
        self.launch.reset_mock()
        self.job = self.base.job
        self.run_id = self.base.run_id
        self.previous = server.read_json(self.job / "status.json")
        self.root = self.job / "android-entries" / KEY
        self.entry = Mock()
        self.entry.freeze.return_value = dict(
            pin_id=KEY, base_commit=BASE, module=":sample", acceptance_count=5,
            clarification_count=1, integration_count=1, prior_change_id="1"*64,
            prior_evidence_id="2"*64, hashes={"private": True})
        self.entry.resume.return_value = dict(
            status="entry_passed", profile="android", module=":sample", iteration=1,
            reason="entry verified", target_module=":ui", caller="ui/ItemModel.kt",
            limits=["device", "rpc"], goal="show local value", focus_id="F4",
            base_commit=BASE, change_id="3"*64, evidence_id="4"*64,
            tests=dict(executed=12, passed=12, failed=0, skipped=0))
        self.entry.verify.return_value = True
        self.enterContext(patch.dict(sys.modules, android_entry=self.entry))

    def confirm(self, pin=KEY):
        return server.resume_android_entry(self.run_id, pin, BASE)

    def test_chat_continuation_runs_batch_and_entry_once(self):
        from chat_session import continue_offline_job, control

        state = self.base.state
        server.save_json(self.job / "status.json", self.base.previous)
        self.base.release()
        self.base.batch.reset_mock()
        identity = self.run_id
        with self.assertRaisesRegex(ValueError, "已关闭"):
            continue_offline_job(state, identity, self.run_id, server.continue_android_offline)
        control("chat_on", state, identity, server.status)
        run = lambda: continue_offline_job(state, identity, self.run_id, server.continue_android_offline)
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual([r["state"] for r in pool.map(lambda _: run(), range(2))], ["running", "running"])
        self.base.finish()
        final = run()
        self.launch.assert_called_once()
        self.base.batch.resume.assert_called_once()
        self.entry.resume.assert_called_once()
        self.assertEqual(final["handoff"]["phase"], "entry_passed")
        self.assertEqual(final["writeback"], "not_applied")
        self.assertTrue(final["android_offline"]["sequence"])
        self.assertEqual(final["android_offline"]["batch"]["tests"]["failed"], 0)
        self.assertIn("依赖后端协议", control("chat_status", state, identity, server.status)["reply"])
        self.assertEqual(batch.snapshot(self.base.other), self.base.other_snapshot)
        self.assertEqual(len(list(self.job.parent.iterdir())), 2)

    def test_automatic_route_preserves_batch_when_entry_cannot_be_verified(self):
        server.save_json(self.job / "status.json", self.base.previous)
        self.base.release()
        self.entry.freeze.side_effect = ValueError("找不到可核验的调用方。")
        server.continue_android_offline(self.run_id)
        self.base.finish()
        final = server.continue_android_offline(self.run_id)
        self.assertEqual(final["handoff"]["phase"], "batch_passed")
        self.assertIn("找不到可核验的调用方", final["handoff"]["reply"])
        self.assertEqual(final["writeback"], "not_applied")
        self.entry.resume.assert_not_called()
        self.launch.assert_called_once()

    def test_entry_retry_preserves_batch_and_runs_one_new_attempt(self):
        approved = self.entry.resume.return_value
        self.entry.resume.return_value = dict(status="blocked", failed_stage="coordinator", reason="no control")
        server.continue_android_offline(self.run_id)
        self.base.finish()
        stopped = server.continue_android_offline(self.run_id)
        self.assertEqual(stopped["android_offline"]["retry_entry_attempt"], 2)
        self.launch.assert_called_once()
        before = server.read_json(self.job / "status.json")
        with self.assertRaises(ValueError):
            server.continue_android_offline(self.run_id, expected_attempt=3)
        self.entry.resume.return_value = approved
        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(lambda _: server.continue_android_offline(self.run_id, expected_attempt=2), range(2)))
        self.assertEqual([x["state"] for x in responses], ["running", "running"])
        self.base.finish()
        final = server.continue_android_offline(self.run_id, expected_attempt=2)
        self.assertEqual(final["handoff"]["phase"], "entry_passed")
        self.assertEqual(final["android_entry"]["attempt"], 2)
        self.assertEqual(server.read_json(self.job / "status.json")["_android_batch"], before["_android_batch"])
        self.assertEqual(self.launch.call_count, 2)
        self.assertEqual(self.entry.resume.call_count, 2)

    def test_read_only_preview_and_bounded_cli(self):
        def cli(*args):
            argv = ["manage.py", "--state", str(self.base.state), "resume-android-entry",
                    self.run_id, *args]
            stdout = StringIO()
            with redirect_stdout(stdout), redirect_stderr(StringIO()), patch.object(sys, "argv", argv):
                manage.main()
            return json.loads(stdout.getvalue())

        before = batch.snapshot(self.job)
        for option in ("--focus-id", "--source"):
            with self.assertRaises(SystemExit):
                cli(option, "override")
        preview = cli()
        self.assertEqual(preview["prior_evidence_id"], "2"*64)
        self.assertEqual(preview["integration_count"], 1)
        self.assertNotIn("hashes", preview)
        self.assertFalse(preview["writeback_allowed"])
        self.assertEqual(batch.snapshot(self.job), before)
        self.launch.assert_not_called()
        active = cli("--pin-id", preview["pin_id"], "--base-commit", preview["base_commit"])
        self.assertEqual(active["state"], "running")
        self.assertNotIn("private answer", json.dumps(active))
        self.assertNotIn("hashes", active["android_entry"])
        self.assertNotIn("android_batch", active)
        self.assertNotIn("android_slice", active)
        self.assertEqual(active["artifacts_dir"], str(self.root / "attempt-1" / "artifacts"))
        self.launch.assert_called_once()

    def test_concurrent_confirmation_and_partial_approval(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual([r["state"] for r in pool.map(lambda _: self.confirm(), range(2))],
                             ["running", "running"])
        self.assertEqual(server.read_json(self.root / "prior-status.json"), self.previous)
        self.base.finish()
        self.entry.resume.assert_called_once()
        current = server.read_json(self.job / "status.json")
        for key in ("_android_batch", "_android_slice", "_discovery", "_answer",
                    "_previous_answers", "_request_sha256"):
            self.assertEqual(current[key], self.previous[key])
        response = self.confirm()
        self.entry.verify.assert_called_with(self.root / "attempt-1" / "artifacts", current["result"])
        self.assertEqual(response["handoff"]["phase"], "entry_passed")
        self.assertEqual(response["execution"]["phase"], "entry_passed")
        self.assertEqual(response["progress"]["events"][-1]["kind"], "ended")
        self.assertEqual(response["usage"]["rounds"][-1]["reason"], "android_entry")
        self.assertEqual(server.get_usage(self.run_id)["outcome"], "entry_passed")
        self.assertIsNone(server.get_usage(self.run_id)["problem"])
        self.assertNotIn("delivery", response)
        self.assertFalse(response["android_entry"]["writeback_allowed"])
        self.assertEqual(response["writeback"], "not_applied")
        for text in ("F4", "show local value", ":ui", "ui/ItemModel.kt", ":sample",
                     "执行 12 项", "未做设备验收", "整单未验收", "不可写回", "3"*64, "4"*64):
            self.assertIn(text, response["handoff"]["reply"])
        for attempt in (self.base.confirm, lambda: server.resume_android_entry(self.run_id),
                        lambda: server.resume_android_slice(self.run_id, "d"*64, BASE, "F1"),
                        lambda: server.resume_android_discovery(self.run_id),
                        lambda: server.preview_change(self.run_id),
                        lambda: server.apply_change(self.run_id, True)):
            with self.assertRaises(ValueError):
                attempt()
        self.launch.assert_called_once()

    def test_no_running_or_unapproved_jobs(self):
        with (self.job / "active.lock").open("rb") as active:
            fcntl.flock(active, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaises(ValueError):
                self.confirm()
        for key, value in (("_android_batch", None), ("_android_slice", None), ("_discovery", None),
                           ("state", "running"), ("result", {"status": "slice_passed"}),
                           ("result", {"status": "needs_changes"}), ("_request_sha256", "0"*64)):
            server.save_json(self.job / "status.json", {**self.previous, key: value})
            with self.assertRaises(ValueError, msg=key):
                self.confirm()
        self.entry.freeze.assert_not_called()
        self.launch.assert_not_called()

    def test_invalid_pin_or_base_cannot_launch(self):
        before = batch.snapshot(self.job)
        for key, base in ((KEY, None), (None, BASE), ("old", BASE), (KEY, "HEAD")):
            with self.assertRaises(ValueError):
                server.resume_android_entry(self.run_id, key, base)
        self.entry.freeze.side_effect = ValueError("previous approval invalidated")
        with self.assertRaisesRegex(ValueError, "approval invalidated"):
            self.confirm()
        self.assertEqual(batch.snapshot(self.job), before)
        self.launch.assert_not_called()

    def test_missing_evidence_cannot_reuse_approval(self):
        self.confirm()
        self.base.finish()
        before = batch.snapshot(self.job)
        self.entry.verify.return_value = False
        self.assertEqual(server.get_usage(self.run_id)["outcome"], "needs_revalidation")
        self.entry.verify.side_effect = FileNotFoundError()
        for reply in (self.confirm(), server.status(self.run_id)):
            self.assertEqual(reply["handoff"]["phase"], "needs_revalidation")
            self.assertNotIn("通过", reply["handoff"]["reply"])
            self.assertNotIn("change_id", reply["result"])
        preview = server.resume_android_entry(self.run_id)
        self.assertNotEqual(preview["pin_id"], KEY)
        self.assertEqual(batch.snapshot(self.job), before)
        self.entry.verify.side_effect = None
        self.entry.verify.return_value = True
        with self.assertRaises(ValueError):
            self.confirm(preview["pin_id"])
        self.launch.assert_called_once()

    def test_stale_stage_and_missing_history_cannot_publish_success(self):
        self.confirm()
        self.base.finish()
        current = server.read_json(self.job / "status.json")
        for key, value in (("_discovery", None), ("_android_batch", None), ("_android_slice", None),
                           ("result", self.previous["result"])):
            server.save_json(self.job / "status.json", {**current, key: value})
            self.assertEqual(server.status(self.run_id)["handoff"]["phase"], "needs_revalidation")

    def test_retry_preserves_previous_artifacts_and_checks_inputs(self):
        self.confirm()
        self.entry.resume.side_effect = OSError("worker failed")
        self.base.finish()
        failure = server.read_json(self.job / "status.json")
        self.assertEqual(self.confirm()["state"], "failed")
        preview = server.resume_android_entry(self.run_id)
        self.entry.freeze.assert_called_with(self.job, self.base.request, self.previous)
        self.assertNotEqual(preview["pin_id"], KEY)
        self.entry.freeze.return_value["prior_evidence_id"] = "0"*64
        with self.assertRaises(ValueError):
            self.confirm(preview["pin_id"])
        self.entry.freeze.return_value["prior_evidence_id"] = "2"*64
        for key in ("_answer", "_android_batch", "_android_slice", "_discovery"):
            server.save_json(self.job / "status.json", {**failure, key: None})
            with self.assertRaises(ValueError):
                server.resume_android_entry(self.run_id)
        server.save_json(self.job / "status.json", failure)
        for _ in range(2):
            self.assertEqual(self.confirm(preview["pin_id"])["android_entry"]["attempt"], 2)
        self.assertEqual(server.read_json(self.root / "prior-status.json"), self.previous)
        self.assertEqual(server.read_json(self.root / "attempt-2" / "prior-failure.json"), failure)
        self.assertEqual(self.launch.call_count, 2)

    def test_paths_and_occupied_attempt_cannot_be_reused(self):
        for pin, attempt in (("../bad", 1), (KEY, 0), (KEY, True)):
            with self.assertRaises(ValueError):
                lifecycle.artifacts(self.job, {"_android_entry": dict(pin_id=pin, attempt=attempt)})
        directory = self.root / "attempt-1" / "artifacts"
        directory.mkdir(parents=True)
        (directory / "existing").write_text("prior review")
        before = batch.snapshot(self.job)
        with self.assertRaises(ValueError):
            self.confirm()
        self.assertEqual(batch.snapshot(self.job), before)
        self.launch.assert_not_called()
