"""Exercise rule agreement on a synthetic string × boolean domain."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from common import WorkflowError

EXAMPLE = Path(__file__).resolve().parents[1] / "examples/task-graph"
with patch.object(sys, "path", [str(EXAMPLE), *sys.path]):
    from rule_contract import points, resolve


class RuleContractTests(unittest.TestCase):
    def setUp(self):
        self.inputs = points(dict(parameters=[dict(values=["x", "y"]), dict(values=[False, True])]))
        self.segments = dict(p="false 时沿用原行为。", q="true 时显示「AB」。")
        self.rows = [
            dict(id="a", args=["x", False], expected="Z", source="f.test.ts", line=2,
                 call="f('x', false)", quote="""expect(f('x', false)).toBe("Z");"""),
            dict(id="b", args=["x", True], expected="A", source="f.test.ts", line=3,
                 call="f('x', true)", quote="""expect(f('x', true)).toBe("A");"""),
        ]
        ready = dict(state="ready", question="", question_ref="")
        self.tester = dict(ready, rules=[
            dict(id="r", when=["*", "false"], ref="p", expected="", reason="沿用原行为"),
            dict(id="s", when=["*", "true"], ref="q", expected="AB", reason="明确给出文案"),
        ], decisions=[
            dict(case="a", rule="r", action="keep", reason="沿用 Z"),
            dict(case="b", rule="s", action="update", reason="A 改为 AB"),
        ])
        self.contract = dict(ready, outcomes=[
            dict(input="i1", ref="p", expected="", reason="false"),
            dict(input="i2", ref="q", expected="AB", reason="true"),
            dict(input="i3", ref="p", expected="", reason="false"),
            dict(input="i4", ref="q", expected="AB", reason="true"),
        ])

    def resolve(self):
        return resolve(self.segments, self.inputs, self.rows, self.tester, self.contract)

    def test_points_preserve_types_and_bound_the_product(self):
        self.assertEqual(self.inputs, dict(i1=["x", False], i2=["x", True],
                                           i3=["y", False], i4=["y", True]))
        flag = dict(values=[False, True])
        self.assertEqual(len(points(dict(parameters=[flag] * 6))), 64)
        for parameters in ([], [dict(values=[])], [flag] * 7):
            with self.subTest(parameters=parameters), self.assertRaises(WorkflowError):
                points(dict(parameters=parameters))

    def test_only_changed_expectation_gets_an_exact_replacement(self):
        result = self.resolve()
        self.assertEqual(result["state"], "ready")
        self.assertEqual(result["decisions"], [
            dict(case="a", input="i1", ref="p", action="keep", before="Z", after="Z"),
            dict(case="b", input="i2", ref="q", action="update", before="A", after="AB"),
        ])
        self.assertEqual(result["changes"], [
            dict(source="f.test.ts", line=3, before="""expect(f('x', true)).toBe("A");""",
                 after="""expect(f('x', true)).toBe("AB");"""),
        ])

    def test_either_side_can_stop_without_granting_edits(self):
        self.segments["q"] = "true 时另行决定。"
        pending = dict(state="needs_clarification", question="true 时显示什么？", question_ref="q")
        for tester, contract in ((dict(pending, rules=[], decisions=[]), self.contract),
                                 (self.tester, dict(pending, outcomes=[]))):
            with self.subTest(tester=tester["state"]):
                result = resolve(self.segments, self.inputs, self.rows, tester, contract)
                self.assertEqual(result, dict(state="needs_clarification", question=pending["question"], ref="q"))

    def test_pending_answer_cannot_include_a_plan(self):
        for answer in (self.tester, self.contract):
            with patch.dict(answer, state="needs_clarification", question="显示什么？", question_ref="q"):
                with self.assertRaises(WorkflowError):
                    self.resolve()

    def test_rules_cannot_skip_or_double_count_unseen_input(self):
        rule, other = self.tester["rules"]
        specific = dict(rule, id="t", when=["y", "false"])
        for rules in ([dict(rule, when=["x", "false"]), other], [rule, other, specific]):
            with self.subTest(rules=rules), self.assertRaises(WorkflowError):
                self.tester["rules"] = rules
                self.resolve()

    def test_disagreement_outside_history_blocks_all_edits(self):
        self.contract["outcomes"][2].update(ref="q", expected="AB")
        with self.assertRaises(WorkflowError):
            self.resolve()

    def test_history_decisions_cannot_expand_or_waive_an_edit(self):
        for item, action in zip(self.tester["decisions"], ["update", "keep"]):
            with self.subTest(case=item["case"]), patch.dict(item, action=action):
                with self.assertRaises(WorkflowError):
                    self.resolve()

    def test_keep_cannot_supply_a_weaker_matcher(self):
        self.tester["decisions"][0]["after"] = """expect(f('x', false)).toContain("Z");"""
        with self.assertRaises(WorkflowError):
            self.resolve()

    def test_keep_requires_affirmative_authorization(self):
        for text in ("不沿用旧行为。", "不要沿用旧行为。", "是否保持不变？", "false 时尚未确定。"):
            with self.subTest(text=text), self.assertRaises(WorkflowError):
                self.segments["p"] = text
                self.resolve()

    def test_label_can_be_a_question_but_an_instruction_cannot_be_tentative(self):
        self.segments["q"] = "true 时显示「是否继续？」。"
        self.tester["rules"][1]["expected"] = "是否继续？"
        for outcome in self.contract["outcomes"][1::2]:
            outcome["expected"] = "是否继续？"
        self.assertEqual(self.resolve()["state"], "ready")
        for clause in ("是否显示「是否继续？」", "不应显示「是否继续？」。", "参考「是否继续？」。"):
            with self.subTest(clause=clause), self.assertRaises(WorkflowError):
                self.segments["q"] = clause
                self.resolve()

    def test_agreement_cannot_replace_source_evidence(self):
        for ref, expected in (("missing", "AB"), ("q", "ABX")):
            with self.subTest(ref=ref, expected=expected), self.assertRaises(WorkflowError):
                self.tester["rules"][1].update(ref=ref, expected=expected)
                for outcome in self.contract["outcomes"][1::2]:
                    outcome.update(ref=ref, expected=expected)
                self.resolve()
