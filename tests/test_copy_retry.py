"""Retry only the failed copy regression, without reapplying the approved patch."""
import unittest
from unittest.mock import patch

from common import git, read, save, sha
import copy_regression
import impact_writeback
import server
import test_impact_writeback as fixture


def snapshot(root):
    """Also catch a rewrite with identical bytes."""
    return {p: (p.stat().st_ino, p.stat().st_mtime_ns, sha(p.read_bytes()))
            for p in root.rglob("*") if ".git" not in p.relative_to(root).parts and p.is_file()}


class CopyRetryTests(unittest.TestCase):
    # Share the approved five-layer fixture without rerunning its write-back tests here.
    setUp = fixture.CopyWritebackTests.setUp
    runner = fixture.CopyWritebackTests.runner
    start = fixture.CopyWritebackTests.start
    model = fixture.CopyWritebackTests.model
    confirm = fixture.CopyWritebackTests.confirm
    begin_vitest = fixture.CopyWritebackTests.begin_vitest
    approved = fixture.CopyWritebackTests.approved
    preview = fixture.CopyWritebackTests.preview
    apply = fixture.CopyWritebackTests.apply

    def interrupted(self):
        _, self.artifacts = self.approved()
        self.token = self.preview()["approval_id"]
        with self.assertRaises(ValueError):
            server.retry_copy(self.key, self.token, 1)
        self.prepare.assert_not_called()
        self.assertFalse((self.receipts/"applying.json").exists())
        # A stopped test process leaves a log but no Vitest report.
        with patch("project._run_bounded", return_value=(1, b"", b"stopped before report")) as proc:
            first = self.apply(self.token)
            proc.assert_called_once()
        self.assertEqual(first["status"], "regression_failed")
        self.assertEqual(first["regression"]["status"], "incomplete")
        self.assertEqual(first["regression"]["attempt"], 1)
        self.assertEqual(first["regression"]["approval_id"], self.token)
        self.assertEqual((self.receipts/"regression/check.log").read_bytes(), b"stopped before report")
        status = server.status(self.key)
        self.assertEqual(status["writeback"], "applied")
        self.assertEqual(status["copy_regression"], first["regression"])
        self.assertEqual(status["handoff"]["phase"], "copy_regression_failed")
        self.assertIn("窗口复核", (self.target/"lib/refund.ts").read_text())

    def test_bad_credentials_and_manual_edits_leave_the_failed_copy_intact(self):
        self.interrupted()
        receipts = snapshot(self.receipts)
        with patch.object(copy_regression, "run") as suite:
            for token, attempt in (("0"*64, 1), (self.token, 2), (self.token, 0),
                                   (self.token, -1), (self.token, True), (self.token, "1")):
                with self.subTest(token=token, attempt=attempt), self.assertRaises(ValueError):
                    server.retry_copy(self.key, token, attempt)
            # Check both a written file and a local edit hidden from git diff.
            git(self.target, "update-index", "--assume-unchanged", "lib/service.ts")
            for path in (self.target/"lib/refund.ts", self.target/"lib/service.ts",
                         self.target/"specs/page.spec.ts", self.workspace/"lib/refund.ts",
                         self.artifacts/"review.json", self.artifacts/"candidate/vitest.json"):
                with self.subTest(path=path):
                    original = path.read_bytes()
                    path.write_bytes(original + b"\n// manual change\n")
                    changed = snapshot(self.target)
                    with self.assertRaises(ValueError):
                        server.retry_copy(self.key, self.token, 1)
                    self.assertEqual(snapshot(self.target), changed)
                    self.assertEqual(path.read_bytes(), original + b"\n// manual change\n")
                    self.assertEqual(snapshot(self.receipts), receipts)
                    path.write_bytes(original)
            suite.assert_not_called()

    def test_repeat_failure_and_success_consume_each_attempt_once(self):
        self.interrupted()
        first = snapshot(self.receipts)
        target = snapshot(self.target)
        source = snapshot(self.workspace)
        calls = list(self.calls)
        history = self.enterContext(patch.object(impact_writeback, "git", wraps=git))
        with patch("project._run_bounded", return_value=(1, b"", b"stopped again")) as proc:
            second = server.retry_copy(self.key, self.token, 1)
            self.assertEqual(second["status"], "regression_failed")
            self.assertEqual(second["regression"]["attempt"], 2)
            self.assertEqual(second["regression"]["approval_id"], self.token)
            failed = snapshot(self.receipts)
            self.assertEqual(server.retry_copy(self.key, self.token, 1)["regression"], second["regression"])
            self.assertEqual(self.apply(self.token)["regression"], second["regression"])
            self.assertEqual(snapshot(self.receipts), failed)
            proc.assert_called_once()
        self.assertLess(first.items(), failed.items())

        # Run the real, unfiltered suite after restoring the runner.
        third = server.retry_copy(self.key, self.token, 2)
        result = third["regression"]
        self.assertEqual(third["run_id"], self.key)
        self.assertEqual(third["status"], "regression_passed")
        self.assertEqual((result["attempt"], result["status"], result["executed"]), (3, "passed", 11))
        candidate = read(self.artifacts/"evidence.json")["candidate"]
        self.assertEqual(result["snapshot_sha256"], candidate["snapshot_sha256"])
        self.assertNotEqual(result["case_artifact_sha256"], candidate["case_artifact_sha256"])
        passed = snapshot(self.receipts)
        self.assertLess(failed.items(), passed.items())
        status = server.status(self.key)
        self.assertEqual(status["handoff"]["phase"], "written_back")
        self.assertEqual(status["copy_regression"], result)
        self.assertEqual(server.retry_copy(self.key, self.token, 2)["regression"], result)
        self.assertEqual(self.apply(self.token)["regression"], result)
        self.assertEqual(snapshot(self.receipts), passed)
        self.assertFalse(any(call.args[:2] == (self.target, "apply") for call in history.call_args_list))
        self.assertEqual(snapshot(self.target), target)
        self.assertEqual(snapshot(self.workspace), source)
        self.assertEqual(self.calls, calls)
        self.assertEqual(self.launch.call_count, 2)

        # A stale approved candidate cannot stand in for corrupted post-write evidence.
        report, = [p for p in passed.keys() - failed.keys() if p.name == "vitest.json"]
        report.write_bytes(b"{}")
        self.assertEqual(server.status(self.key)["handoff"]["phase"], "needs_revalidation")
        with self.assertRaises(ValueError):
            server.retry_copy(self.key, self.token, 2)
        self.assertEqual(self.prepare.call_count, 3)

    def test_lost_result_consumes_request_but_not_the_next_explicit_retry(self):
        self.interrupted()
        target = snapshot(self.target)
        folder = self.receipts/"retries/2"

        # A stop before accepting a retry leaves no half-created numbered attempt.
        with patch.object(impact_writeback, "save", side_effect=OSError("disk full")), self.assertRaises(OSError):
            server.retry_copy(self.key, self.token, 1)
        self.assertFalse(folder.exists())
        self.assertEqual(server.status(self.key)["copy_regression"]["attempt"], 1)
        self.prepare.assert_called_once()

        def lose_power(path, data):
            if path == folder/"result.json":
                raise SystemExit("power lost before final receipt")
            save(path, data)

        # Even a green raw report must not turn a half-finished attempt into approval.
        with patch.object(impact_writeback, "save", side_effect=lose_power), self.assertRaises(SystemExit):
            server.retry_copy(self.key, self.token, 1)
        self.assertTrue((folder/"started.json").is_file())
        self.assertFalse((folder/"result.json").exists())
        self.assertEqual(read(folder/"regression/checks.json")["status"], "passed")
        pending = snapshot(self.receipts)
        status = server.status(self.key)
        self.assertEqual(status["handoff"]["phase"], "copy_regression_failed")
        second = status["copy_regression"]
        self.assertEqual((second["attempt"], second["status"]), (2, "incomplete"))
        self.assertEqual(server.retry_copy(self.key, self.token, 1)["regression"], second)
        self.assertEqual(snapshot(self.receipts), pending)
        self.assertEqual(self.prepare.call_count, 2)

        retry = server.retry_copy(self.key, second["approval_id"], second["attempt"])
        self.assertEqual(retry["status"], "regression_passed")
        self.assertEqual(retry["regression"]["attempt"], 3)
        self.assertEqual(self.prepare.call_count, 3)
        self.assertLess(pending.items(), snapshot(self.receipts).items())
        self.assertEqual(snapshot(self.target), target)
