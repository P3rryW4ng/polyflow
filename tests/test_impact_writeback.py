"""Exercise both approvals through the bound chat and the real Git copy."""
import json
import os
from pathlib import Path
import shutil
import sys
import unittest
from unittest.mock import patch

import chat_session
from common import WorkflowError, git, save
import copy_regression
import impact_execution
import server
import test_impact_execution as execution
from workspace import view
from writeback_target import copy_binding


class CopyWritebackTests(unittest.TestCase):
    # Use the existing five-layer sample. Only role output and the npm install are fixtures.
    runner = execution.ConfirmationTests.runner
    start = execution.ConfirmationTests.start
    model = execution.ConfirmationTests.model
    confirm = execution.ConfirmationTests.confirm
    begin_vitest = execution.ConfirmationTests.begin_vitest

    def setUp(self):
        execution.ConfirmationTests.setUp(self)
        self.target = self.root/"copy"
        with view(self.workspace) as (repo, _, _):
            git(repo, "clone", "--template=", "--no-local", "--no-hardlinks", "--", str(repo), str(self.target))
        self.config["writeback_copy"] = copy_binding(self.target, self.state, self.config)
        save(self.state/"config.json", self.config)

    def preview(self):
        return chat_session.preview_bound_copy(self.state, self.identity, self.key, server.preview_copy)

    def apply(self, approval):
        return chat_session.confirm_bound_copy(self.state, self.identity, self.key, approval, server.confirm_copy)

    def approved(self):
        if (sys.platform != "darwin" or not os.getenv("POLYFLOW_TYPESCRIPT_PATH")
                or not shutil.which("node") or not shutil.which("npm")):
            self.skipTest("needs local macOS TS toolchain")
        first, offline = self.begin_vitest()
        self.key = first["run_id"]
        self.receipts = self.state/"writebacks"/self.key/"v1"
        with patch.object(impact_execution, "prepare", side_effect=offline):
            result = self.confirm(first)
        self.assertIn("delivery", result, result["handoff"])
        self.prepare = self.enterContext(patch.object(copy_regression, "prepare", side_effect=offline))
        return first["handoff"]["preview_id"], Path(result["artifacts_dir"])

    def test_preview_alone_cannot_offer_a_write(self):
        self.key = self.start()["run_id"]
        with self.assertRaisesRegex(ValueError, "终审"):
            self.preview()
        with self.assertRaisesRegex(ValueError, "终审"):
            self.apply("0"*64)
        self.assertEqual(self.calls, ["coordinator"])
        self.assertFalse(git(self.target, "status", "--porcelain").stdout)

    def test_write_only_the_reviewed_copy_then_verify_and_replay_the_same_run(self):
        dev_id, out = self.approved()
        with self.assertRaisesRegex(ValueError, "写回预览"):
            self.apply(dev_id)
        offer = self.preview()
        approval = offer["approval_id"]
        self.assertEqual(offer["status"], "preview")
        self.assertNotEqual(approval, dev_id)
        self.assertEqual(offer["diff"].encode(), (out/"change.patch").read_bytes())
        self.assertIn(offer["diff"], offer["reply"])
        self.assertIn(str(self.target), offer["reply"])
        self.assertEqual(self.preview(), offer)
        with self.assertRaisesRegex(ValueError, "写回预览"):
            self.apply(dev_id)
        with self.assertRaisesRegex(ValueError, "不能写回"):
            server.apply_change(self.key, True)
        # Disk must be checked as well as Git status, before either a marker or patch is written.
        git(self.target, "update-index", "--assume-unchanged", "lib/refund.ts")
        for path in (self.workspace/"lib/refund.ts", self.target/"lib/refund.ts", self.target/"specs/page.spec.ts",
                     out/"change.patch", out/"review.json", out/"candidate/vitest.json"):
            raw = path.read_bytes()
            path.write_bytes(raw+b" ")
            with self.subTest(path=path), self.assertRaises(ValueError):
                self.apply(approval)
            self.assertEqual(path.read_bytes(), raw+b" ")
            path.write_bytes(raw)
            self.assertFalse((self.receipts/"applying.json").exists())
        git(self.target, "update-index", "--no-assume-unchanged", "lib/refund.ts")
        self.prepare.assert_not_called()
        self.assertFalse(git(self.target, "status", "--porcelain").stdout)
        head = git(self.target, "rev-parse", "HEAD").stdout
        result = self.apply(approval)
        self.assertEqual(result["status"], "applied", result.get("regression"))
        self.assertEqual(result["regression"]["executed"], 11)
        self.assertEqual(set(git(self.target, "diff", "--name-only").stdout.decode().splitlines()),
                         set(offer["files"]))
        self.assertEqual(git(self.target, "rev-parse", "HEAD").stdout, head)
        self.assertFalse(git(self.target, "diff", "--cached").stdout)
        self.assertIn("申请复核", (self.workspace/"lib/refund.ts").read_text())
        self.assertIn("窗口复核", (self.target/"lib/refund.ts").read_text())
        self.assertEqual(self.apply(approval)["status"], "already_applied")
        self.assertEqual(self.preview()["status"], "already_applied")
        status = server.status(self.key)
        self.assertEqual(status["handoff"]["phase"], "written_back")
        self.assertEqual(status["handoff"]["original_writeback"], "not_applied")
        self.assertEqual(status["copy_regression"], result["regression"])
        for path in (self.target/"lib/refund.ts", self.receipts/"regression/vitest.json"):
            raw = path.read_bytes()
            path.write_bytes(raw+b" ")
            self.assertEqual(server.status(self.key)["handoff"]["phase"], "needs_revalidation")
            with self.assertRaises(ValueError):
                self.apply(approval)
            path.write_bytes(raw)
        self.prepare.assert_called_once()
        self.assertEqual(self.launch.call_count, 2)

    def test_interrupted_regression_is_not_a_pass_or_a_second_write(self):
        self.approved()
        token = self.preview()["approval_id"]
        with patch.object(copy_regression, "run", side_effect=WorkflowError("interrupted")) as suite:
            for _ in range(2):
                self.assertEqual(self.apply(token)["status"], "regression_failed")
            suite.assert_called_once()
        # Derived results must come from the fresh report, never a leftover field on the job.
        path = self.state/"jobs"/self.key/"status.json"
        save(path, dict(json.loads(path.read_bytes()), copy_regression=dict(status="passed", executed=999)))
        status = server.status(self.key)
        self.assertEqual(status["writeback"], "applied")
        self.assertEqual(status["copy_regression"]["status"], "incomplete")
        self.assertEqual(status["handoff"]["phase"], "copy_regression_failed")
        self.assertNotIn("写回后副本完整回归（Vitest）：11 项全部通过", status["handoff"]["reply"])
        self.assertIn("申请复核", (self.workspace/"lib/refund.ts").read_text())
