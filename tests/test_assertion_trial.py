"""Policy checks for independently changing two expectations in one unittest method."""
from copy import deepcopy
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from common import WorkflowError
EXAMPLE = Path(__file__).resolve().parents[1] / "examples/task-graph"
with patch.object(sys, "path", [str(EXAMPLE), *sys.path]):
    from assertion_trial import FIXTURE, HISTORY, authorized_changes, candidates, extract
    from history_update import audit_update
    from schedule_check import expectations


class AssertionTrialTests(unittest.TestCase):
    def setUp(self):
        body = FIXTURE.read_bytes()
        rows = extract(HISTORY, body)
        self.data = dict(tests={HISTORY:(body, False)}, rows=rows, facts=dict(current=dict(value=84)),
                         expected=expectations(84, 90), decision=dict(ref="p5", changed_interval=[85, 90]),
                         payload=dict(requirement=[dict(segments=[dict(id="p5")])]))
        failures = [["probes", "Probes", r["probe"]] for r in rows if r["day"] in (85,90)]
        self.measurements = dict(target=dict(separate=dict(failed=failures)))
        self.allowed = authorized_changes(self.data, self.measurements)
        self.plan = dict(decisions=[])
        for row in rows:
            n = row["day"]
            update = n in (85,90)
            self.plan["decisions"].append(dict(
                case=row["id"], action="update" if update else "keep", reason="期限延长", refs=["p5"],
                before=row["quote"] if update else "",
                after=f"self.assertEqual(label.render({n}), '预售，{n} 天后发货')" if update else ""))

    def test_independent_line_scope_and_negative_control(self):
        suites, weak = candidates(self.data, self.plan, self.allowed)
        original = self.data["tests"][HISTORY][0].splitlines()
        def changed(name):
            candidate = suites[name][HISTORY][0].splitlines()
            return [n for n,(a,b) in enumerate(zip(original, candidate, strict=True),1) if a!=b]
        self.assertEqual(changed("exact"), [10,11])
        self.assertEqual(changed("prefix"), [9,10,11])
        self.assertIn("render(84)", weak["after"])
        self.assertEqual(suites["exact"][HISTORY][0].splitlines()[9:11],
                         suites["prefix"][HISTORY][0].splitlines()[9:11])
        with self.assertRaises(WorkflowError):
            audit_update(self.data["tests"], suites["prefix"], list(self.allowed.values()))

    def test_first_failure_is_insufficient_and_unrelated_failures_cannot_authorize_edits(self):
        failed = self.measurements["target"]["separate"]["failed"]
        failed.pop()
        with self.assertRaises(WorkflowError):
            authorized_changes(self.data, self.measurements)
        failed.append(["probes","Probes","test_line_9"])
        with self.assertRaises(WorkflowError):
            authorized_changes(self.data, self.measurements)

    def test_every_line_requires_one_identifiable_decision(self):
        for field, value in (("case", self.data["rows"][1]["id"]), ("case", "unknown"),
                             ("action","keep"), ("after","pass"), ("refs", ["history.py"])):
            plan = deepcopy(self.plan)
            plan["decisions"][2][field] = value
            with self.subTest(field=field, value=value), self.assertRaises(WorkflowError):
                candidates(self.data, plan, self.allowed)
        self.plan["decisions"].pop()
        with self.assertRaises(WorkflowError):
            candidates(self.data, self.plan, self.allowed)

    def test_cannot_delete_weaken_or_change_the_input_of_a_neighbour(self):
        suites, weak = candidates(self.data, self.plan, self.allowed)
        candidate = suites["exact"][HISTORY][0]
        for replacement in ("", "pass", weak["after"], weak["before"].replace("84", "85")):
            altered = candidate.replace(weak["before"].encode(), replacement.encode())
            with self.subTest(replacement=replacement), self.assertRaises(WorkflowError):
                audit_update(self.data["tests"], {HISTORY:(altered,False)}, list(self.allowed.values()))
