"""Cross-file coverage checks for finite pure-function inputs."""
from copy import deepcopy
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
with patch.object(sys, "path", [str(ROOT / "examples/task-graph"), str(ROOT), *sys.path]):
    from common import WorkflowError
    from coverage_relations import check_relations


class CoverageRelationsTests(unittest.TestCase):
    def setUp(self):
        self.a = dict(id="a.test.ts:2", source="a.test.ts", endpoint="f.ts", args=["x", False],
                      normalized=["x", False], expected="A", line=2)
        self.b = dict(self.a, id="b.test.ts:3", source="b.test.ts", line=3)
        self.c = dict(self.a, id="new", source="c.test.ts", endpoint="g.ts")
        self.ab = dict(left=self.a["id"], right=self.b["id"], kind="duplicate", reason="调用相同")
        self.ac = dict(left=self.a["id"], right="new", kind="independent", reason="不同入口")
        self.bc = dict(self.ac, left=self.b["id"])

    def test_every_pair_including_additions_is_checked_and_sorted_without_mutation(self):
        rows = [self.c, self.b, self.a]
        reported = [self.bc, dict(self.ac, left="new", right=self.a["id"]), self.ab]
        original = deepcopy((rows, reported))
        self.assertEqual(check_relations(rows, reported), [self.ab, self.ac, self.bc])
        self.assertEqual((rows, reported), original)
        with self.assertRaises(WorkflowError):
            check_relations(rows, reported[1:])

    def test_distinct_calls_can_share_business_inputs(self):
        for variant in (dict(self.c, args=["x"], expected="B"),
                        dict(self.c, endpoint="f.ts", args=["y", False])):
            with self.subTest(variant=variant):
                self.assertEqual(check_relations([self.a, variant], [self.ac]), [self.ac])
                with self.assertRaises(WorkflowError):
                    check_relations([self.a, variant], [dict(self.ac, kind="duplicate")])

    def test_same_file_or_distinct_normalized_inputs_are_out_of_scope(self):
        for variant in (dict(self.c, source=self.a["source"]), dict(self.c, normalized=["x", "false"])):
            with self.subTest(variant=variant):
                self.assertEqual(check_relations([self.a, variant], []), [])
                with self.assertRaises(WorkflowError):
                    check_relations([self.a, variant], [self.ac])

    def test_invalid_reports_are_rejected(self):
        reverse = dict(self.ab, left=self.b["id"], right=self.a["id"])
        for report in ([self.ab, self.ab], [self.ab, reverse], [self.ab, self.ac],
                       [dict(self.ab, kind="independent")], [dict(self.ab, reason="  ")],
                       [dict(self.ab, left=self.b["id"])], [dict(self.ab, reason=None)], [{}], None):
            with self.subTest(report=report), self.assertRaises(WorkflowError):
                check_relations([self.a, self.b], report)

    def test_exact_expectation_conflict_and_duplicate_ids_block_verification(self):
        with self.assertRaisesRegex(WorkflowError, "预期"):
            check_relations([self.a, dict(self.b, expected="A ")], [])
        with self.assertRaises(WorkflowError):
            check_relations([self.a, self.a], [])


if __name__ == "__main__":
    unittest.main()
