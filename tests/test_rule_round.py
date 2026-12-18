"""A second answer can supersede just one part of a previously accepted rule."""
from copy import deepcopy
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from common import WorkflowError, read, save

EXAMPLE = Path(__file__).resolve().parents[1] / "examples/task-graph"
with patch.object(sys, "path", [str(EXAMPLE), *sys.path]):
    from rule_contract import points
    from rule_round import affected, revise
    import rule_round
    import rule_verify


class RuleRoundTests(unittest.TestCase):
    def setUp(self):
        self.ref = "doc#L9"
        self.answer = ("我确认仅在活动取消时线上购买的已过期且未核销票范围内，"
                       "替代原需求第 9 行和第一次答复，按钮改为「线上复核」。其余情形保持不变。")
        self.inputs = points(dict(parameters=[dict(values=["web", "desk"]),
                                              dict(values=["active", "used", "expired"]),
                                              dict(values=[False, True])]))
        outcomes = {tag: dict(ref="doc#L3", expected="") for tag in self.inputs}
        for tag in ("i6", "i12"):
            outcomes[tag] = dict(ref="answer-1", expected="申请复核")
        self.prior = dict(state="ready", outcomes=outcomes, decisions=[])
        self.data = dict(inputs=self.inputs, rows=[])
        for line, tag in enumerate(("i12", "i6"), 8):
            call = f"refundLabel('{self.inputs[tag][0]}', 'expired', true)"
            self.prior["decisions"].append(dict(case=f"old-{line}", input=tag, ref="answer-1",
                                                action="update", before="已过期", after="申请复核"))
            self.data["rows"].append(dict(id=f"new-{line}", args=self.inputs[tag], source="f.test.ts",
                                          line=line, call=call, expected="申请复核",
                                          quote=f'expect({call}).toBe("申请复核");'))
        self.plan = dict(state="replace", scope=[["web", "expired", "true"]],
                         supersedes=[self.ref, "answer-1"], expected="线上复核", reason="只修订线上票")
        self.tester = dict(state="ready", question="", question_ref="", rules=[
            dict(id="R", when=["web", "expired", "true"], ref="answer-2",
                 expected="线上复核", reason="第二次答复指定"),
        ], decisions=[dict(case="new-9", rule="R", action="update", reason="线上票改文案")])

    def test_revision_reuses_the_other_channel_and_edits_only_the_current_assertion(self):
        before = deepcopy(self.prior)
        self.assertEqual(affected(self.inputs, self.prior, self.answer, self.plan, self.ref), {"i6"})
        result = revise(self.data, self.prior, self.answer, self.plan, self.ref, self.tester)
        self.assertEqual(self.prior, before)
        self.assertEqual(result["recalculated"], ["i6"])
        self.assertCountEqual(result["reused"], self.inputs.keys() - {"i6"})
        self.assertEqual(result["outcomes"], dict(before["outcomes"], i6=dict(
            ref="answer-2", expected="线上复核")))
        self.assertEqual([(d["case"], d["action"], d["before"], d["after"])
                          for d in result["decisions"]], [
            ("new-8", "keep", "申请复核", "申请复核"),
            ("new-9", "update", "申请复核", "线上复核"),
        ])
        old = self.data["rows"][1]["quote"]
        self.assertEqual(result["changes"], [dict(source="f.test.ts", line=9, before=old,
                                                  after=old.replace("申请复核", "线上复核"))])

    def test_protected_inputs_and_wholesale_replacement_are_rejected(self):
        for mask in (["web", "expired", "false"], ["web", "expired", "*"], ["*", "expired", "true"]):
            with self.subTest(mask=mask), self.assertRaises(WorkflowError):
                affected(self.inputs, self.prior, self.answer, dict(self.plan, scope=[mask]), self.ref)

    def test_unrecorded_desk_input_is_still_checked_in_full_regression(self):
        self.data["rows"].pop(0)
        self.prior["decisions"].pop(0)
        result = revise(self.data, self.prior, self.answer, self.plan, self.ref, self.tester)
        self.assertEqual(len(result["decisions"]), 1)
        self.data.update(tests={"specs/refund.spec.ts": (b"", False)},
                         code={"lib/refund.ts": (b"", False)},
                         payload=dict(signature={"name": "refundLabel"}))
        _, suite, cases = rule_verify.probes(self.data, result)
        self.assertEqual(len(cases), 12)
        self.assertIn('expect(refundLabel("desk", "expired", true)).toBe("申请复核");',
                      suite["specs/contract.spec.ts"][0].decode())

    def test_revision_replaces_public_approval_and_rejects_previous_question(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(rule_round, "checkpoint"), \
                patch.object(rule_round, "continue_job"), patch.object(rule_round, "role_call") as role:
            job = Path(tmp)
            old = dict(state="verified", approved=True, candidate_id="old", question_id="q1")
            pending = dict(question_id="q1", ref=self.ref)
            save(job/"status.json", old)
            save(job/"continuation/accepted.json", {"source_ref": "answer-1"})
            data = dict(payload=dict(requirement=[], signature={}))
            role.return_value = dict(question="哪个渠道？", refs=[self.ref, "answer-1"], reason="范围未定")
            with patch("builtins.print"):
                asked = rule_round.round_two(None, data, job, pending, "revise", "q1", "修改一个渠道")
            self.assertEqual(asked, read(job/"status.json"))
            self.assertEqual(asked["state"], "needs_clarification")
            self.assertNotIn("approved", asked)
            self.assertNotIn("candidate_id", asked)
            self.assertNotEqual(asked["question_id"], "q1")
            self.assertEqual(read(job/"continuation/round-2/previous.json"), old)
            with self.assertRaises(WorkflowError):
                rule_round.round_two(None, data, job, pending, "answer", "q1", self.answer)
            self.assertEqual(role.call_count, 1)
            self.assertEqual(read(job/"status.json"), asked)

    def test_both_superseded_sources_are_required(self):
        for source in (self.ref, "answer-1"):
            with self.subTest(source=source), self.assertRaises(WorkflowError):
                affected(self.inputs, self.prior, self.answer, dict(self.plan, supersedes=[source]), self.ref)

    def test_answer_must_directly_support_the_new_label(self):
        for answer in (self.answer.replace("线上复核", "人工复核"), self.answer.replace("改为", "不得改为")):
            with self.subTest(answer=answer), self.assertRaises(WorkflowError):
                affected(self.inputs, self.prior, answer, self.plan, self.ref)

    def test_tester_must_agree_on_scope_source_and_label(self):
        for change in (dict(when=["*", "expired", "true"]), dict(ref="answer-1"), dict(expected="人工复核")):
            with self.subTest(change=change), patch.dict(self.tester["rules"][0], change):
                with self.assertRaises(WorkflowError):
                    revise(self.data, self.prior, self.answer, self.plan, self.ref, self.tester)
