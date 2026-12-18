"""Check partial rule recovery and answer handling on a synthetic string × boolean domain."""
from copy import deepcopy
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from common import WorkflowError

EXAMPLE = Path(__file__).resolve().parents[1] / "examples/task-graph"
with patch.object(sys, "path", [str(EXAMPLE), *sys.path]):
    from rule_contract import points
    from rule_delta import ANSWER, conflict, delta_payloads, freeze, merge, recovery_payloads


class RuleDeltaTests(unittest.TestCase):
    def setUp(self):
        signature = dict(parameters=[dict(values=["x", "y"]), dict(values=[False, True])])
        segments = dict(p="false 时显示「K」。", q="true 时另行决定。")
        self.question = dict(question_id="Q", ref="q", question="true 时显示什么？")
        self.answer = "true 时显示「D」。"
        rows = [
            dict(id="a", args=["x", False], expected="A", source="f.test.ts", line=2,
                 call="f('x', false)", quote="""expect(f('x', false)).toBe("A");"""),
            dict(id="b", args=["x", True], expected="B", source="f.test.ts", line=3,
                 call="f('x', true)", quote="""expect(f('x', true)).toBe("B");"""),
            dict(id="c", args=["y", False], expected="K", source="f.test.ts", line=4,
                 call="f('y', false)", quote="""expect(f('y', false)).toBe("K");"""),
        ]
        inputs = points(signature)
        payload = dict(signature=signature, requirement=segments, old_code="old")
        self.data = dict(inputs=inputs, rows=rows, segments=segments, payload=payload, payloads={
            "tester": dict(payload, cases={r["id"]: r["quote"] for r in rows}),
            "coordinator": dict(payload, inputs=inputs),
        })
        self.partial = dict(pending=[["*", "true"]], rules=[
            dict(id="K1", when=["*", "false"], ref="p", expected="K", reason="明确文案"),
        ], decisions=[
            dict(case="a", rule="K1", action="update", reason="A 改为 K"),
            dict(case="c", rule="K1", action="keep", reason="已是 K"),
        ])
        self.known = dict(pending=["i4", "i2"], outcomes=[
            dict(input=tag, ref="p", expected="K", reason="false") for tag in ("i1", "i3")
        ])
        self.tester = dict(state="ready", question="", question_ref="", rules=[
            dict(id="D1", when=["*", "true"], ref=ANSWER, expected="D", reason="答复指定"),
        ], decisions=[dict(case="b", rule="D1", action="update", reason="B 改为 D")])
        self.check = dict(state="resolved", reason="仅 true", scope=[["*", "true"]], conflicts=[],
                          outcomes=[dict(input=tag, ref=ANSWER, expected="D", reason="true")
                                    for tag in ("i2", "i4")])

    def freeze(self):
        return freeze(self.data, self.question, self.partial, self.known)

    def test_recovery_requires_agreement_before_authorizing_any_edits(self):
        frozen = self.freeze()
        self.assertEqual(frozen["question_id"], "Q")
        self.assertEqual(frozen["pending"], ["i2", "i4"])
        self.assertEqual(set(frozen["fixed"]["outcomes"]), {"i1", "i3"})
        self.assertEqual([r["action"] for r in frozen["fixed"]["decisions"]], ["update", "keep"])
        for item in (frozen, frozen["fixed"]):
            self.assertNotIn("changes", item)
        for pending in (["i2", "i3"], ["i2", "i4", "i4"]):
            with self.subTest(pending=pending), patch.dict(self.known, pending=pending):
                with self.assertRaises(WorkflowError):
                    self.freeze()

    def test_recovery_cannot_predetermine_pending_inputs(self):
        with patch.dict(self.partial["rules"][0], when=["*", "*"]), self.assertRaises(WorkflowError):
            self.freeze()
        with patch.dict(self.partial, decisions=self.partial["decisions"] + self.tester["decisions"]):
            with self.assertRaises(WorkflowError):
                self.freeze()

    def test_delta_dispatches_only_open_inputs_and_matching_history(self):
        initial = recovery_payloads(self.data, self.question)
        for package in initial.values():
            self.assertNotIn("answer", package)
            self.assertEqual(package["open_ref"], "q")
        delta = delta_payloads(self.data, self.question, self.freeze(), self.answer)
        self.assertEqual(set(delta), {"tester", "coordinator"})
        for package in delta.values():
            self.assertEqual(package["inputs"], {"i2": ["x", True], "i4": ["y", True]})
            self.assertEqual(package["answer"], dict(id=ANSWER, text=self.answer))
            self.assertTrue({"old_code", "history", "decisions", "outcomes"}.isdisjoint(package))
        self.assertEqual(delta["tester"]["cases"], {"b": self.data["rows"][1]["quote"]})
        self.assertEqual(delta["tester"]["requirement"], {"q": self.data["segments"]["q"]})
        self.assertNotIn("cases", delta["coordinator"])
        self.assertEqual(delta["coordinator"]["requirement"], self.data["segments"])

    def test_merge_preserves_frozen_decisions_and_original_row_order(self):
        frozen = self.freeze()
        original = deepcopy(frozen)
        result = merge(self.data, frozen, self.answer, self.tester, self.check)
        self.assertEqual(frozen, original)
        self.assertEqual(result["reused"], ["i1", "i3"])
        self.assertEqual(result["recalculated"], ["i2", "i4"])
        self.assertEqual(result["decisions"][::2], original["fixed"]["decisions"])
        for tag, outcome in original["fixed"]["outcomes"].items():
            self.assertEqual(result["outcomes"][tag], outcome)
        self.assertEqual(result["outcomes"]["i4"], dict(ref=ANSWER, expected="D"))
        self.assertEqual([(r["line"], r["after"]) for r in result["changes"]], [
            (2, """expect(f('x', false)).toBe("K");"""),
            (3, """expect(f('x', true)).toBe("D");"""),
        ])

    def test_tester_cannot_widen_delta_even_when_coordinator_scope_is_exact(self):
        self.tester["rules"][0]["when"] = ["*", "*"]
        with self.assertRaises(WorkflowError):
            merge(self.data, self.freeze(), self.answer, self.tester, self.check)

    def test_coordinator_can_stop_a_conflict_without_a_tester_plan(self):
        frozen = self.freeze()
        answer = "全部显示「D」。"
        check = dict(self.check, state="conflict", scope=[["*", "*"]], conflicts=["p"],
                     reason="涉及 false", outcomes=[])
        rejected = conflict(self.data, frozen, answer, check)
        self.assertEqual(rejected["state"], "rejected")
        self.assertEqual(rejected["extra"], ["i1", "i3"])
        self.assertEqual(rejected["conflicts"], ["p"])

    def test_claiming_resolution_cannot_hide_a_broader_scope(self):
        frozen = self.freeze()
        answer = "全部显示「D」。"
        self.check["scope"] = [["*", "*"]]
        rejected = conflict(self.data, frozen, answer, self.check)
        self.assertEqual(rejected["conflicts"], ["p"])
        with self.assertRaises(WorkflowError):
            merge(self.data, frozen, answer, self.tester, self.check)

    def test_scope_must_cover_every_pending_input_exactly_once(self):
        for scope in ([["x", "true"]], [["*", "true"], ["x", "true"]], [["z", "true"]]):
            with self.subTest(scope=scope), patch.dict(self.check, scope=scope):
                with self.assertRaises(WorkflowError):
                    merge(self.data, self.freeze(), self.answer, self.tester, self.check)

    def test_missing_outcome_or_history_decision_blocks_merge(self):
        with patch.dict(self.check, outcomes=self.check["outcomes"][:1]), self.assertRaises(WorkflowError):
            conflict(self.data, self.freeze(), self.answer, self.check)
        with patch.dict(self.tester, decisions=[]), self.assertRaises(WorkflowError):
            merge(self.data, self.freeze(), self.answer, self.tester, self.check)

    def test_only_real_sources_and_exact_answer_text_are_accepted(self):
        for changes in (dict(conflicts=["unknown"]), dict(outcomes=[
                dict(r, ref="p") for r in self.check["outcomes"]])):
            with self.subTest(changes=changes), patch.dict(self.check, changes):
                with self.assertRaises(WorkflowError):
                    conflict(self.data, self.freeze(), self.answer, self.check)
        with self.assertRaises(WorkflowError):
            merge(self.data, self.freeze(), "true 时显示「DD」。", self.tester, self.check)
