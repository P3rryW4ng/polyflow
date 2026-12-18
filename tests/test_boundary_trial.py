"""Experiment gates. No model, saved responses or hidden cases are needed."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from common import WorkflowError, save
from property_testing import integer_cases

EXAMPLE = Path(__file__).resolve().parents[1] / "examples/task-graph"
with patch.object(sys, "path", [str(EXAMPLE), *sys.path]):
    from boundary_trial import BOUNDARY, PROPERTY, SEEDS, plan_inputs, version
    from boundary_score import samples, verify


class BoundaryTrialTests(unittest.TestCase):
    def test_no_numeric_hints_and_no_automatic_discovery_by_sampler(self):
        documents = {"src/example.py": "def render(days):\n    if days >= 47:\n        return 'later'\n",
                     "policy.md": "Long notice starts after six weeks."}
        shared = {"documents": documents, "role_contract": "test"}
        comparison = version(shared, PROPERTY)
        treatment = version(shared, BOUNDARY)
        self.assertEqual(comparison["documents"], treatment["documents"])
        self.assertNotRegex(treatment["role_contract"], r"\d")
        empty = plan_inputs(treatment, BOUNDARY, {"findings": []})
        self.assertEqual(empty, plan_inputs(comparison, PROPERTY, {}))
        for seed, batch in zip(SEEDS, empty["batches"], strict=True):
            self.assertEqual(tuple(batch["values"]), integer_cases(seed))

    def test_only_verified_new_points_and_not_the_old_example_change_the_batch(self):
        code = "def render(days):\n    if days > 42:\n        return 'late'\n"
        request = {"documents": {"src/example.py": code, "tests/test_old.py": "assert render(321) == 'late'"}}
        entry = dict(op=">", value=42, condition="if days > 42:", source="src/example.py",
                     reason="Confirmed later behaviour", references=[dict(source="tests/test_old.py", quote="render(321)")])
        control = plan_inputs(request, PROPERTY, {})["batches"]
        trial = plan_inputs(request, BOUNDARY, {"findings": [entry]})
        self.assertEqual(trial["rules"][0]["points"], [41, 42, 43, 44])
        for a, b in zip(control, trial["batches"], strict=True):
            self.assertEqual(len(b["values"]), len(a["values"]))
            self.assertEqual(set(b["values"]) - set(a["values"]), {41, 42, 43, 44} - set(a["values"]))
        with self.assertRaises(WorkflowError):
            plan_inputs(request, BOUNDARY, {"findings": [dict(entry, value=321)]})

    def test_label_only_allowed_in_new_protocol_and_no_changes_to_constants(self):
        path = "src/dispatch/label.py"
        code = "UNTIL = 5\ndef render(days):\n    return days\n"
        def paper(body):
            return dict(faults=[dict(key="f01", path=path, content=body, description="sample")])
        source = {path: (code.encode(), False)}
        with self.assertRaises(WorkflowError):
            samples(paper(code), source, "faults")
        self.assertEqual(samples(paper(code), source, "faults", include_label=True)[0].acceptance_id, "A1")
        with self.assertRaises(WorkflowError):
            samples(paper(code.replace("5", "6")), source, "faults", include_label=True)

    def test_drift_stops_before_exam_can_be_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            save(path/"seal.json", {})
            save(path/"delivery.json", {"changed": True})
            with self.assertRaisesRegex(WorkflowError, "封存"):
                verify(path/"original", path, path/"unavailable")
