"""No saved job or model required. Run the historical assertions in isolation."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from common import WorkflowError, text_files

EXAMPLE = Path(__file__).resolve().parents[1] / "examples/task-graph"
with patch.object(sys, "path", [str(EXAMPLE), *sys.path]):
    import history_review as review
    from history_trial import BRIEF, expectations, reference
    from history_update import proposed_suite
    from history_verify import off_by_one


class MigrationTests(unittest.TestCase):
    def setUp(self):
        file = "tests/test_schedule_history.py"
        path = "src/dispatch/label.py"
        history = (EXAMPLE/"schedule-conflict/test_schedule_history.py").read_text()
        prior = {file: (history.encode(), False)}
        code = {path: ((EXAMPLE/"boundary-fixture/label.py").read_bytes(), False)}
        cls = "test_schedule_history.ScheduleHistory"
        keep = (file, cls, "test_last_confirmed_day")
        update = (file, cls, "test_first_unconfirmed_day")
        cases = {c[1]+"."+c[2]:c for c in (keep, update)}
        before = history.splitlines()[10].strip()
        self.after = "self.assertEqual(label.render(85), '预售，85 天后发货')"
        # A different approved limit must produce the same decision at this input.
        self.data = dict(code=code, tests=prior, target=reference(code, 84, 94), cases=cases,
                         payload=dict(requirement=[dict(segments=[dict(id="L5")])],
                                      history=text_files(prior, prior), old_code=text_files(code, code)),
                         expected=expectations(84, 94), decision=dict(changed_interval=[85,94], ref="L5"),
                         binding={}, failed={update}, facts=dict(current=dict(source=path),
                         historical_assertions=[dict(source=file, method=update[2], day=85,
                            expected="发货时间待确认", quote=before, line=11)]))
        self.keep = dict(case=cls+"."+keep[2], refs=["L5"], reason="未改变", action="keep", before="", after="")
        self.edit = dict(case=cls+"."+update[2], refs=["L5"], reason="延长", action="update", before=before,
                         after=self.after)
        self.plan = dict(decisions=[self.keep, self.edit])

    def test_requires_independent_reason_and_exact_coverage(self):
        for decisions in ([self.edit], [self.keep, self.edit, self.edit],
                          [self.keep, dict(self.edit, refs=["code"])],
                          [dict(self.keep, reason=""), self.edit],
                          [self.keep, dict(self.edit, after="self.assertTrue(label.render(85))")],
                          [dict(self.keep, action="update"), self.edit]):
            with self.subTest(decisions=decisions), self.assertRaises(WorkflowError):
                proposed_suite(self.data, dict(decisions=decisions))

    def test_a_failing_test_alone_never_authorizes_a_change(self):
        self.data["decision"]["changed_interval"] = [86, 94]
        with self.assertRaises(WorkflowError):
            proposed_suite(self.data, self.plan)

    def test_blind_inputs_and_versioned_review(self):
        self.assertNotRegex(BRIEF, r"[0-9]")
        suites = review.variants(self.data, self.plan)
        good = review.review_input(self.data, suites["exact"], {})
        other = review.review_input(self.data, suites["prefix"], {})
        self.assertEqual(good["role_contract"], other["role_contract"])
        self.assertNotIn("startswith", good["diff"])
        self.assertNotIn(self.after, other["diff"])
        self.assertNotIn("decisions", good)
        reply = dict(candidate_id=good["candidate_id"], evidence_id=good["evidence_id"], approved=True,
                     reason="更新预期", observed="测试通过", inferred="能检出偏差", code_quote=self.after)
        review.verify_review(reply, good)
        for payload in (other, review.review_input(self.data, suites["exact"], {"changed": True})):
            with self.assertRaises(WorkflowError):
                review.verify_review(reply, payload)
        with self.assertRaises(WorkflowError):
            review.verify_review(dict(reply, code_quote=self.edit["before"]), good)

    def test_same_red_green_results_different_detection(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name, suite in review.variants(self.data, self.plan).items():
                folder = Path(tmp)/name
                result = review.test_pair(folder, self.data, suite)
                self.assertEqual(len(result["code"]["failed"]), 1)
                self.assertFalse(result["target"]["failed"])
                for shift in (-1, 1):
                    code, _ = off_by_one(self.data, shift)
                    row = review.run_suite(folder/str(shift), code, suite, set(self.data["cases"].values()))
                    self.assertEqual(row["failed"], result["code"]["failed"] if name == "exact" else [])
