"""Continuation state, stale receipts and idempotency, without external services."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from common import WorkflowError, read, save

EXAMPLE = Path(__file__).resolve().parents[1] / "examples/task-graph"
with patch.object(sys, "path", [str(EXAMPLE), *sys.path]):
    import rule_resume as resume
    import rule_verify


class ResumeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.job = Path(tmp.name).resolve()
        self.base = self.job/"continuation"
        self.pending = dict(state="needs_clarification", question="显示什么？", ref="p", question_id="original")
        self.data = dict(binding={}, payload=dict(requirement=[dict(name="doc")]), payloads=dict(developer={}))
        self.fixed = dict(question_id="original", pending=["x"], fixed={"outcomes":{"y":{}}})
        self.answer = "统一显示「新的」。"
        self.verdict = dict(state="ready", checkpoint="abc", recalculated=["x"], reused=["y"])
        save(self.job/"status.json", self.pending)
        save(self.base/"pending.json", self.pending)

    def test_stale_question_never_opens_a_delta(self):
        with patch.object(resume, "original", return_value=self.pending), patch.object(resume, "checkpoint") as cp:
            with self.assertRaises(WorkflowError):
                resume.run(None, self.data, self.job, "answer", "unknown", self.answer)
            cp.assert_not_called()
            self.assertEqual(read(self.job/"status.json"), self.pending)

    def test_legacy_recovery_does_not_receive_the_answer(self):
        legacy = self.job/"other"
        legacy.mkdir()
        with patch.object(resume, "original", return_value=self.pending), \
                patch.object(resume, "checkpoint", return_value=self.fixed) as cp, \
                patch.object(resume, "continue_job") as process:
            resume.run(None, self.data, legacy, "answer", "original", self.answer)
            cp.assert_called_once_with(None, self.data, legacy, self.pending, replay=False)
            process.assert_called_once_with(None, self.data, legacy, self.pending, self.fixed,
                                            self.answer, replay=False)

    def test_original_question_and_source_follow_the_developer_and_review(self):
        entry = resume.answer_entry(self.pending, self.answer)
        updated = resume.delivery(self.data, entry, self.verdict)
        dev = updated["payloads"]["developer"]
        self.assertEqual(dev["question"], self.pending["question"])
        self.assertEqual(dev["requirement"], updated["payload"]["requirement"])
        self.assertEqual(dev["requirement"][1]["segments"], [dict(id="answer-1", text=self.answer)])
        self.assertEqual(len(self.data["payload"]["requirement"]), 1)
        self.assertNotIn("recalculated", dev)
        self.assertEqual(updated["binding"]["question_id"], self.pending["question_id"])

    def test_rejection_cannot_consume_question_or_dispatch_further_work(self):
        denied = dict(state="rejected", reason="扩大了范围")
        with patch.object(resume, "delta_payloads", return_value={"coordinator": {}}), \
                patch.object(resume, "role_call", return_value={}) as roles, \
                patch.object(resume, "conflict", return_value=denied), self.assertRaises(WorkflowError):
            self.submit()
        self.assertEqual(roles.call_count, 1)
        self.assertEqual(roles.call_args.args[3], "coordinator")
        self.assertFalse((self.base/"accepted.json").exists())
        self.assertEqual(read(self.job/"status.json"), self.pending)

    def submit(self):
        return resume.continue_job(None, self.data, self.job, self.pending, self.fixed, self.answer, replay=False)

    @patch("builtins.print")
    def test_completed_retry_does_not_relaunch_and_a_different_answer_is_rejected(self, _print):
        approved = dict(approved=True, candidate_id="tested", evidence_id="evidence")
        result = {"reviews": {"exact": approved}}
        entry = resume.answer_entry(self.pending, self.answer)
        folder = self.base/resume.digest(entry)
        with patch.object(resume, "collect", return_value=self.verdict) as analysis, \
                patch.object(resume, "role_call") as developer, \
                patch.object(rule_verify, "verify_delivery", return_value=result), \
                patch.object(resume, "unique_calls", return_value=9):
            first = self.submit()
            self.assertEqual(first["state"], "verified")
            self.assertFalse(analysis.call_args.kwargs["replay"])
            self.assertFalse(developer.call_args.kwargs["replay"])
            with self.assertRaises(WorkflowError):
                self.submit()
            save(folder/"status.json", result)
            save(folder/"evidence.json", {})
            self.assertEqual(self.submit(), first)
            self.assertTrue(analysis.call_args.kwargs["replay"])
            self.assertTrue(developer.call_args.kwargs["replay"])
            before = analysis.call_count
            self.answer = "另一个决定"
            with self.assertRaises(WorkflowError):
                self.submit()
            self.assertEqual(analysis.call_count, before)
            self.assertEqual(read(self.base/"accepted.json"), entry)

    def test_checkpoint_change_stops_before_the_answer(self):
        args = (None, self.data, self.job, self.pending)
        with patch.object(resume, "recovery_payloads", return_value={"coordinator": {}, "tester": {}}), \
                patch.object(resume, "role_call", return_value={}), \
                patch.object(resume, "unique_calls"), \
                patch.object(resume, "freeze", side_effect=lambda *a, **kw: dict(self.fixed)):
            saved = resume.checkpoint(*args, replay=False)
            self.assertEqual(resume.checkpoint(*args, replay=True), saved)
            save(self.base/"checkpoint.json", dict(saved, pending=["y"]))
            with self.assertRaises(WorkflowError):
                resume.checkpoint(*args, replay=True)
