"""Validate the blind rule experiment without invoking any model or fixing its answers."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from common import WorkflowError, save

EXAMPLE = Path(__file__).resolve().parents[1] / "examples/task-graph"
with patch.object(sys, "path", [str(EXAMPLE), *sys.path]):
    import rule_trial
    import rule_verify


class RuleTrialTests(unittest.TestCase):
    def test_project_has_a_discoverable_runner_and_separate_tests(self):
        files, profile = rule_trial.project()
        self.assertEqual(profile["architecture"]["runner"]["script"], "check:tickets")
        self.assertEqual(profile["test_roots"], ["specs"])
        self.assertEqual(profile["production_roots"], ["lib"])
        self.assertFalse(any(key.endswith(".md") for key in files))

    def test_inference_without_sharing_plans_or_answers(self):
        files, plan = rule_trial.project()
        runner = type("Runner", (), {"lock_sha256": "test"})()
        api = dict(name="f", parameters=[dict(name="a", values=[False, True])])
        rows = [dict(title="case1", suite="suite", call="f(true)", quote="old", id="l1")]
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(rule_trial, "inventory", return_value=rows), \
                patch.object(rule_trial, "signature", return_value=api), \
                patch.object(rule_trial.role_notes, "capture", return_value={"sha256": {}}):
            data = rule_trial.prepare(Path(tmp), "clear.md", runner)
        shared = {"requirement", "old_code", "signature", "role_contract"}
        payloads = data["payloads"]
        self.assertEqual(set(payloads["tester"]), shared | {"history", "cases"})
        self.assertEqual(set(payloads["developer"]), shared)
        self.assertEqual(set(payloads["coordinator"]), shared | {"inputs"})
        self.assertEqual(payloads["coordinator"]["inputs"], {"i1": [False], "i2": [True]})
        self.assertEqual(payloads["tester"]["requirement"][0]["name"], "policy.md")
        self.assertEqual(payloads["tester"]["history"],
                         {p: files[p][0].decode() for p in plan["test_files"]})

    def test_pending_state_never_dispatches_developer_or_executes(self):
        pending = dict(state="needs_clarification", question="哪个动作？", ref="q")
        data = dict(binding={}, runner=type("Runner", (), {"plan": {}})())
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(rule_trial, "decision", return_value=pending), \
                patch.object(rule_verify, "decision", return_value=pending), \
                patch.object(rule_verify, "HistoryRunner") as runner:
            out = Path(tmp)/"test"
            with patch.object(rule_trial, "invoke",
                              side_effect=lambda root, data, folder, role, schema: folder.mkdir()) as calls:
                rule_trial.infer(None, data, out)
                self.assertEqual([c.args[3] for c in calls.call_args_list], ["tester", "coordinator"])
            rule_verify.verify(None, data, out)
            save(out/"developer/result.json", {})
            with self.assertRaises(WorkflowError):
                rule_verify.verify(None, data, out)
            runner.assert_not_called()

    def test_dynamic_probe_uses_typed_inputs_and_previous_version(self):
        code = b"export function f(a: boolean) { return 'old'; }"
        data = dict(code={"logic/unit.ts": (code, False)}, tests={"check/base.spec.ts": (b"", False)},
                    payload={"signature": {"name": "f"}}, inputs={"i1": [False], "i2": [True]})
        verdict = {"outcomes": {"i1": {"expected": ""}, "i2": {"expected": 'x"y'}}}
        _, suite, keys = rule_verify.probes(data, verdict)
        self.assertEqual(suite["check/original.ts"], (code, False))
        body = suite["check/contract.spec.ts"][0].decode()
        self.assertIn("expect(f(false)).toBe(original(false))", body)
        self.assertIn(r'expect(f(true)).toBe("x\"y")', body)
        self.assertEqual(len(keys), 2)

    def test_review_approval_cannot_override_program_or_hide_unrelated_edits(self):
        path = "a.spec.ts"
        data = dict(tests={path: (b"old\nretained\n", False)})
        verdict = dict(changes=[dict(source=path, line=1, before="old", after="new")])
        suites = dict(exact={path: (b"new\nretained\n", False)}, control={path: (b"new\nweak\n", False)})
        reviews = dict(exact=dict(approved=True), control=dict(approved=False, code_quote="weak"))
        check = lambda: rule_verify.acceptance(data, verdict, suites, dict(after="weak"), reviews)
        self.assertEqual(check(), {"exact": True, "control": False})
        for overrides in ({"approved": True}, {"code_quote": "new"}):
            with patch.dict(reviews["control"], overrides), self.assertRaises(WorkflowError):
                check()
        with patch.dict(suites, exact=suites["control"]), self.assertRaises(WorkflowError):
            check()
