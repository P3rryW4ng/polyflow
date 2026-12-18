"""Offline checks for the shipping trial's historical assertion and review."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from common import WorkflowError

EXAMPLE = Path(__file__).resolve().parents[1] / "examples/task-graph"
with patch.object(sys, "path", [str(EXAMPLE), *sys.path]):
    from history_update import audit_update, require_verdict

HISTORY = "tests/test_schedule_history.py"
BEFORE = "self.assertEqual(label.render(85), '发货时间待确认')"
AFTER = "self.assertEqual(label.render(85), '预售，85 天后发货')"


class HistoryUpdateTests(unittest.TestCase):
    def setUp(self):
        prior = (EXAMPLE / "schedule-conflict/test_schedule_history.py").read_text()
        line = prior.splitlines().index("        " + BEFORE) + 1
        self.change = dict(source=HISTORY, line=line, before=BEFORE, after=AFTER)
        self.original = {HISTORY: (prior.encode(), False)}
        self.updated = prior.replace(BEFORE, AFTER)
        self.candidate = {HISTORY: (self.updated.encode(), False)}

    def test_only_day_85_expected_text_changes(self):
        audit_update(self.original, self.candidate, [self.change])

    def test_rejects_missing_duplicate_or_stale_authorization(self):
        change = self.change
        for changes in ([], [change, change], [dict(change, line=0)], [dict(change, line=1)],
                        [dict(change, before=BEFORE.replace("85", "86"))]):
            with self.subTest(changes=changes), self.assertRaises(WorkflowError):
                audit_update(self.original, self.candidate, changes)

    def test_rejects_no_change_or_different_file_set(self):
        with self.assertRaises(WorkflowError):
            audit_update(self.original, self.original, [dict(self.change, after=BEFORE)])
        extra = {**self.candidate, "tests/test_b.py": (b"", False)}
        for candidate in (self.original, {}, extra):
            with self.subTest(paths=list(candidate)), self.assertRaises(WorkflowError):
                audit_update(self.original, candidate, [self.change])

    def test_rejects_weakened_assertions_or_unrelated_edits(self):
        for before, after in ((AFTER, "pass"), (AFTER, "self.assertTrue(label.render(85))"),
                              ("render(84)", "render(85)"), ("def test_", "def skip_"),
                              ("        " + AFTER, "            " + AFTER)):
            candidate = {HISTORY: (self.updated.replace(before, after).encode(), False)}
            with self.subTest(replacement=after), self.assertRaises(WorkflowError):
                audit_update(self.original, candidate, [self.change])


class VerdictTests(unittest.TestCase):
    def setUp(self):
        self.candidate = "a" * 64
        self.evidence = "b" * 64
        self.reply = dict(candidate_id=self.candidate, evidence_id=self.evidence, approved=True,
                          reason="第 85 天符合新要求", observed="只有第 85 天的预期变化",
                          inferred="第 84 天的断言仍有效", code_quote=AFTER)

    def test_bound_approval_and_rejection_are_both_valid_verdicts(self):
        require_verdict(self.reply, self.candidate, self.evidence)
        rejection = dict(self.reply, approved=False, reason="缺少第 91 天的回归记录")
        require_verdict(rejection, self.candidate, self.evidence)

    def test_rejects_drift_and_invalid_fields(self):
        for override in (dict(candidate_id="c" * 64), dict(evidence_id="d" * 64),
                         dict(approved="false"), dict(reason=" \t")):
            with self.subTest(override=override), self.assertRaises(WorkflowError):
                require_verdict(dict(self.reply, **override), self.candidate, self.evidence)

    def test_rejects_incomplete_review(self):
        for field in self.reply:
            reply = self.reply.copy()
            del reply[field]
            with self.subTest(missing=field), self.assertRaises(WorkflowError):
                require_verdict(reply, self.candidate, self.evidence)
