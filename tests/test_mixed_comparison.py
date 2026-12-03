"""Check the example's release decision independently of the paid model calls."""
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


PATH = Path(__file__).resolve().parents[1] / "examples/mixed-tabs/compare.py"
SPEC = spec_from_file_location("mixed_tabs_comparison", PATH)
comparison = module_from_spec(SPEC)
SPEC.loader.exec_module(comparison)


class MixedComparisonGateTests(unittest.TestCase):
    def summarize(self, before, after, *, strict=False):
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(comparison, "verify", return_value={"verified_source_footprint": True}), \
                patch.object(comparison, "walkthrough"):
            root = Path(tmp)
            status = comparison.write_comparison(root, {"base": "example", "model": "test"},
                                                 {"before": before, "after": after}, True, strict)
            return status, comparison.read(root / "comparison.json")["outcomes"]

    @staticmethod
    def row(final_approved):
        return {"status": "needs_changes", "initial_review_verified": True,
                "device_review": {"verified": True}, "final_review_passed": final_approved}

    def test_real_baseline_rejection_is_visible_with_both_exit_policies(self):
        rows = (self.row(False), self.row(True))
        released, normal = self.summarize(*rows)
        strict, observed = self.summarize(*rows, strict=True)
        self.assertTrue(released)
        self.assertFalse(strict)
        self.assertEqual(normal, observed)
        self.assertFalse(normal["both_final_reviews_approved"])
        self.assertEqual(normal["before"]["final"], "needs_changes")

    def test_refused_improved_arm_blocks_release(self):
        self.assertFalse(self.summarize(self.row(True), self.row(False))[0])
        self.assertTrue(self.summarize(self.row(True), self.row(True), strict=True)[0])

    def test_missing_initial_or_supplementary_review_blocks_either_arm(self):
        for key in ("initial_review_verified", "device_review"):
            for arm in ("before", "after"):
                with self.subTest(key=key, arm=arm):
                    rows = {"before": self.row(True), "after": self.row(True)}
                    del rows[arm][key]
                    released, observed = self.summarize(**rows)
                    self.assertFalse(released)
                    self.assertEqual(observed[arm]["final"], "pending")
