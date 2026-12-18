"""The synthetic shipping history has several expectations in a single method."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from common import WorkflowError

EXAMPLE = Path(__file__).resolve().parents[1] / "examples/task-graph"
with patch.object(sys, "path", [str(EXAMPLE), *sys.path]):
    from assertion_inventory import extract, isolate
    from history_review import run_suite
    from schedule_check import reference

SOURCE = "tests/test_schedule_history.py"
HISTORY = (EXAMPLE / "schedule-conflict/test_schedule_combined.py").read_text()
FIRST = "self.assertEqual(label.render(0), '今天发货')"


class AssertionInventoryTests(unittest.TestCase):
    def test_preserves_line_identity_and_spelling(self):
        rows = extract(SOURCE, HISTORY.encode())
        self.assertEqual([r["day"] for r in rows], [0, 84, 85, 90, 91])
        self.assertEqual(rows[2], dict(id=SOURCE + ":10", source=SOURCE, line=10,
                                       method="test_shipping_promises", day=85,
                                       expected="发货时间待确认", probe="test_line_10",
                                       quote="self.assertEqual(label.render(85), '发货时间待确认')"))
        quote = 'self.assertEqual(label.render(3), "三天后发货")'
        single = HISTORY.split(FIRST)[0] + quote + "\r\n"
        row, = extract(SOURCE, single.encode())
        self.assertEqual(row["quote"], quote)
        self.assertIn(quote.encode(), isolate([row]))

    def test_two_failures_are_visible_independently(self):
        rows = extract(SOURCE, HISTORY.encode())
        code = {"src/dispatch/label.py": ((EXAMPLE / "boundary-fixture/label.py").read_bytes(), False)}
        cases = {(SOURCE, "test_schedule_history.AssertionProbes", row["probe"]) for row in rows}
        with tempfile.TemporaryDirectory() as tmp:
            result = run_suite(Path(tmp) / "checks", reference(code, 84, 90),
                               {SOURCE: (isolate(rows), False)}, cases)
        self.assertEqual([c[2] for c in result["failed"]], ["test_line_10", "test_line_11"])

    def test_rejects_other_module_class_and_method_behavior(self):
        for old, new in (
            ("import unittest", "import unittest, os"),
            ("unittest\n\nfrom dispatch", "unittest; from dispatch"),
            ("from dispatch", "from .dispatch"),
            ("class ScheduleHistory", "@skip()\nclass ScheduleHistory"),
            ("ScheduleHistory", "label"),
            ("unittest.TestCase", "unittest.TestCase, metaclass=call()"),
            ("    def test_", "    def setUp(self): pass\n    def test_"),
            ("    def test_", "    def test_extra(self): pass\n    def test_"),
            ("    def test_", "    @skip()\n    def test_"),
            ("    def test_", "    def skip_"),
            ("(self):", "(self, x=call()):"),
            ("(self):", "(self) -> call():"),
        ):
            with self.subTest(new=new), self.assertRaises(WorkflowError):
                extract(SOURCE, HISTORY.replace(old, new).encode())
        for body in (b"", b"\xff", b"# coding: latin1\n" + HISTORY.encode(),
                     HISTORY.split(FIRST)[0].encode(), (HISTORY + "call()").encode(),
                     (HISTORY + "class Extra(unittest.TestCase): pass").encode()):
            with self.subTest(body=body[:20]), self.assertRaises(WorkflowError):
                extract(SOURCE, body)

    def test_rejects_ambiguous_or_computed_assertions(self):
        for replacement in (
            "pass", "if flag: " + FIRST, FIRST + "\n        call()",
            FIRST + "; " + FIRST.replace("(0)", "(1)"), FIRST.replace("(0)", "(\n0)"),
            FIRST.replace("assertEqual", "assertTrue"), FIRST.replace("label.", "other."),
            FIRST.replace("'今天发货'", "f'{call()}'"), FIRST.replace("'今天发货'", "None"),
            FIRST.replace("'今天发货'", "'今天发货', msg=call()"),
            *(FIRST.replace("(0)", f"({value})") for value in
              ("84", "True", "-1", "0.0", "day", "0 + 1", "call()", "0, x=call()")),
        ):
            with self.subTest(replacement=replacement), self.assertRaises(WorkflowError):
                extract(SOURCE, HISTORY.replace(FIRST, replacement).encode())
