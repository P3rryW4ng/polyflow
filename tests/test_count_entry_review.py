"""A review may only approve the candidate whose launcher and store were exercised."""
from copy import deepcopy
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


path = Path(__file__).resolve().parents[1] / "examples/count-entry/review.py"
spec = spec_from_file_location("count_entry_review", path)
review = module_from_spec(spec)
spec.loader.exec_module(review)


class CountEntryReview(unittest.TestCase):
    def test_same_candidate_required_after_role_returns_and_when_reusing_review(self):
        docs = {"contract": {"acceptance": [{"id": "COUNT"}]}}
        identity = {"change_id": "candidate", "commit": "revision", "evidence_id": "tested",
                    "apk_sha256": "installed", "developer": {"mode": "replay"}}
        verdict = {"change_id": "candidate", "commit": "revision", "evidence_id": "tested", "approved": True,
                   "standards_met": True, "reason": "Bound to the tested launcher.",
                   "checks": [{"id": "COUNT", "passed": True, "reason": "Observed rows."}]}
        receipt = {"backend": "codex", "role": "reviewer", "model": review.MODEL, "environment_access": False,
                   "reachable_mcp_services": 0, "thread_id": "t", "response_id": "r", "turn_id": "r"}
        with tempfile.TemporaryDirectory() as folder, patch.object(review, "Rooms") as broker:
            root = Path(folder)
            broker.return_value.call.return_value = verdict
            broker.return_value.calls = [{"receipt": receipt}]
            changed = {**identity, "apk_sha256": "new-apk"}
            with patch.object(review, "inputs", side_effect=[(docs, identity), (docs, changed)]):
                with self.assertRaisesRegex(ValueError, "changed while"):
                    review.run(root)
            self.assertFalse((root / "review.json").exists())
            with patch.object(review, "inputs", return_value=(docs, identity)):
                self.assertTrue(review.run(root)["approved"])
            with patch.object(review, "inputs", return_value=(docs, changed)):
                with self.assertRaisesRegex(ValueError, "different source"):
                    review.run(root, verify_only=True)

    def test_same_red_green_assertions_and_actual_rows_required(self):
        stages = []
        for fixed in (False, True):
            stage = {"sdk": "35", "suite_sha256": "same", "passed": fixed, "started_at": "2026-01-01T00:00:00+00:00",
                     "finished_at": "2026-01-01T00:00:00+00:00", "scenarios": {}}
            for sample, seed in (("fresh", None), ("empty", []), ("saved", ["A", "A", "B"])):
                rows = ["首页内容", "已收藏 2 项"]
                if fixed:
                    rows = ["首页内容", "已收藏 3 项"] if seed else ["首页内容"]
                stage["scenarios"][sample] = {"seed_titles": seed, "activity": "example.favorites.MainActivity",
                                              "visible_rows": rows, "tabs": ["首页"], "passed": fixed}
            stages.append(stage)
        red, green = stages
        review.check_device_pair(red, green)
        expanded = deepcopy(green)
        expanded["scenarios"]["saved"]["tabs"].append("收藏")
        with self.assertRaises(ValueError):
            review.check_device_pair(red, expanded)
        rewired = deepcopy(green)
        rewired["suite_sha256"] = "different"
        with self.assertRaises(ValueError):
            review.check_device_pair(red, rewired)
