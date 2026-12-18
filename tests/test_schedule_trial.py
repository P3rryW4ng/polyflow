"""Offline evidence, precedence, and same-question tests for the shipping trial."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from common import WorkflowError
from schedule_decision import checked_analysis, decision

EXAMPLE = Path(__file__).resolve().parents[1] / "examples/task-graph"
with patch.object(sys, "path", [str(EXAMPLE), *sys.path]):
    from schedule_check import check, expectations
    from schedule_resolve import accept

CODE = "src/dispatch/label.py"
HISTORY = "tests/test_schedule_history.py"
QUOTE = "只有备货天数超过 94 天时，才将整条提示改为「发货时间待确认」。"


class ScheduleTests(unittest.TestCase):
    def setUp(self):
        self.docs = {"policy.md": QUOTE, CODE:(EXAMPLE/"boundary-fixture/label.py").read_text(),
                     HISTORY:(EXAMPLE/"schedule-conflict/test_schedule_history.py").read_text()}
        refs = [dict(source=HISTORY, quote=line) for line in self.docs[HISTORY].splitlines()
                if "self.assertEqual" in line]
        self.raw = dict(current=dict(value=84, op=">", source=CODE, condition="if days > MAX_CONFIRMED_DAYS:",
                                    reason="previous", references=refs),
                        requirement_quote=QUOTE, assessment="conflict", impact="affected callers")
        self.waiting = dict(state="needs_clarification", question_id="q", questions=["首次切换日？"])

    def test_old_facts_do_not_enter_the_target(self):
        report = checked_analysis(self.docs, self.raw)
        self.assertEqual([r["day"] for r in report["historical_assertions"]], [84,85])
        self.assertNotIn("limit", report)
        self.raw["current"]["references"].pop()
        with self.assertRaisesRegex(WorkflowError, "历史断言"):
            checked_analysis(self.docs, self.raw)

    def test_comment_not_an_assertion(self):
        self.docs[HISTORY] = self.docs[HISTORY].replace("self.assertEqual", "pass  # self.assertEqual")
        with self.assertRaises(WorkflowError):
            checked_analysis(self.docs, self.raw)

    def test_forged_request_and_inaccurate_code_rejected(self):
        with self.assertRaises(WorkflowError):
            checked_analysis(self.docs, dict(self.raw, requirement_quote=QUOTE.replace("94","91")))
        self.raw["current"]["value"] = 94
        with self.assertRaises(WorkflowError):
            checked_analysis(self.docs, self.raw)

    def test_cannot_promote_old_documents_to_authority(self):
        mock = dict(questions=[], acceptance=[dict(id="test", verification="test",
                    evidence=[dict(ref="old", quote=QUOTE)])])
        for path in (CODE, HISTORY, "user-notes.md"):
            with self.assertRaises(WorkflowError):
                decision([dict(name=path, segments=[dict(id="old", text=QUOTE)])], mock, 84)

    def test_resume_accepts_the_first_unconfirmed_day_without_an_off_by_one(self):
        answer = "从第 94 天起显示「发货时间待确认」。"
        entry = accept(self.waiting, "q", answer)
        self.assertEqual(entry["source_ref"], "answer-1")
        docs = [dict(name="用户答复 1", segments=[dict(id="answer-1", text=entry["answer"])])]
        contract = dict(questions=[], acceptance=[dict(id="Q1", verification="test",
                        evidence=[dict(ref="answer-1", quote=answer)])])
        self.assertEqual(decision(docs, contract, 84)["changed_interval"], [85,93])
        self.assertEqual(expectations(84,93)[94][0], "发货时间待确认")
        self.assertEqual(expectations(84,93)[93][0], "预售，93 天后发货")

    def test_retry_idempotent_wrong_question_and_conflicting_retry_rejected(self):
        entry = accept(self.waiting, "q", QUOTE)
        resolved = dict(state="resolved", answers=[entry])
        self.assertIsNone(accept(resolved, "q", QUOTE))
        with self.assertRaises(WorkflowError):
            accept(self.waiting, "other", QUOTE)
        with self.assertRaises(WorkflowError):
            accept(resolved, "q", "changed")

    def test_pending_blocks_before_making_an_output_directory(self):
        with tempfile.TemporaryDirectory() as tmp, patch("schedule_check.pinned") as pinned:
            job = Path(tmp).resolve()
            pinned.return_value = (None, self.waiting, None, None, None, None)
            with self.assertRaisesRegex(WorkflowError, "尚未获得"):
                check(job, job, job/"output")
            self.assertFalse((job/"output").exists())
