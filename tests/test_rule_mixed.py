"""A single revision updates one old assertion, preserves another and fills one gap."""
from copy import deepcopy
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from common import WorkflowError

EXAMPLE = Path(__file__).resolve().parents[1] / "examples/task-graph"
with patch.object(sys, "path", [str(EXAMPLE), *sys.path]):
    from rule_contract import points
    from rule_round import revise


def row(case, line, channel, status, label):
    call = f"refundLabel('{channel}', '{status}', true)"
    return dict(id=case, title=case, args=[channel, status, True], source="refund.spec.ts", line=line,
                call=call, expected=label, quote=f'expect({call}).toBe("{label}");')


class MixedRevisionTests(unittest.TestCase):
    def setUp(self):
        inputs = points(dict(parameters=[dict(values=["web", "desk"]),
                                         dict(values=["active", "used", "expired"]),
                                         dict(values=[False, True])]))
        self.data = dict(inputs=inputs, rows=[row("active", 6, "desk", "active", "原路退款"),
                                              row("web", 8, "web", "expired", "申请复核")])
        outcomes = {tag: dict(ref="doc#L3", expected="") for tag in inputs}
        outcomes["i8"] = dict(ref="doc#L7", expected="原路退款")
        for tag in ("i6", "i12"):
            outcomes[tag] = dict(ref="answer-1", expected="申请复核")
        self.prior = dict(state="ready", outcomes=outcomes)
        self.answer = ("我确认替代原要求与第一次答复，其他规则保持不变。\n"
                       "活动取消时，线上购买（web）的已过期且未核销票改为「线上复核」。\n"
                       "活动取消时，窗口购买（desk）的已过期且未核销票改为「窗口复核」。")
        targets = [
            dict(when=["web", "expired", "true"], ref="answer-2#L2", expected="线上复核", reason="线上票"),
            dict(when=["desk", "expired", "true"], ref="answer-2#L3", expected="窗口复核", reason="窗口票")]
        self.plan = dict(state="replace", reason="按渠道修订", supersedes=["doc#L9", "answer-1"], targets=targets)
        self.tester = dict(state="ready", question="", question_ref="",
                           rules=[dict(deepcopy(t), id=r) for t, r in zip(targets, ("W", "D"))],
                           decisions=[dict(case="web", action="update", rule="W", reason="线上票改文案"),
                                      dict(case="active", action="keep", rule="doc#L7", reason="仍在有效期")],
                           additions=[dict(when=["desk", "expired", "true"], rule="D",
                                           title="窗口过期票", reason="只有线上过期票断言")])

    def revise(self, **fields):
        return revise(self.data, self.prior, self.answer, self.plan, "doc#L9", dict(self.tester, **fields))

    def test_update_keep_and_add_have_distinct_sources(self):
        before = deepcopy(self.prior)
        result = self.revise()
        self.assertEqual(self.prior, before)
        self.assertCountEqual(result["recalculated"], ["i6", "i12"])
        self.assertEqual(result["invalidated"], {tag: before["outcomes"][tag] for tag in ("i6", "i12")})
        self.assertCountEqual(result["reused"], self.data["inputs"].keys() - {"i6", "i12"})
        self.assertEqual(result["outcomes"], dict(before["outcomes"],
            i6=dict(ref="answer-2#L2", expected="线上复核"), i12=dict(ref="answer-2#L3", expected="窗口复核")))
        self.assertEqual(result["decisions"], [
            dict(case="active", input="i8", ref="doc#L7", action="keep", before="原路退款", after="原路退款"),
            dict(case="web", input="i6", ref="answer-2#L2", action="update", before="申请复核", after="线上复核")])
        old = self.data["rows"][1]["quote"]
        self.assertEqual(result["changes"], [dict(source="refund.spec.ts", line=8, before=old,
                                                  after=old.replace("申请复核", "线上复核"))])
        self.assertEqual(result["additions"], [dict(input="i12", title="窗口过期票", reason="只有线上过期票断言",
                                                    ref="answer-2#L3", expected="窗口复核")])

    def test_each_rule_decision_and_gap_is_required_exactly_once(self):
        for key in ("rules", "decisions", "additions"):
            items = self.tester[key]
            for index, item in enumerate(items):
                for invalid in (items[:index] + items[index + 1:], [*items, item]):
                    with self.subTest(key=key, index=index, count=len(invalid)), self.assertRaises(WorkflowError):
                        self.revise(**{key: invalid})

    def test_no_fabricated_keep_unauthorized_update_or_redundant_addition(self):
        update, keep = self.tester["decisions"]
        gap, = self.tester["additions"]
        web, desk = self.tester["rules"]
        for item, change in (
            (update, dict(action="keep", rule="answer-1")), (update, dict(rule="D")),
            (keep, dict(rule="doc#L3")), (keep, dict(reason=" ")), (keep, dict(action="update", rule="D")),
            (gap, dict(rule="W")), (web, dict(ref="answer-1")), (desk, dict(when=["desk", "*", "true"])),
        ):
            with self.subTest(item=item, change=change), patch.dict(item, change), self.assertRaises(WorkflowError):
                self.revise()
        with self.assertRaises(WorkflowError):
            self.revise(additions=[gap, dict(gap, when=web["when"], rule="W", title="重复线上票")])

    def test_coordinator_cannot_omit_a_source_or_repeat_a_target(self):
        web, desk = self.plan["targets"]
        for change in (dict(supersedes=["answer-1"]), dict(supersedes=["doc#L9"]),
                       dict(targets=[web]), dict(targets=[web, desk, web])):
            with self.subTest(change=change), patch.dict(self.plan, change), self.assertRaises(WorkflowError):
                self.revise()

    def test_agreement_cannot_authorize_unrelated_inputs_or_swapped_citations(self):
        with patch.dict(self.prior["outcomes"]["i12"], ref="doc#L3"), self.assertRaises(WorkflowError):
            self.revise()
        web, desk = self.plan["targets"]
        for changes in (
            (dict(when=["web", "expired", "*"]), {}),
            (dict(ref="answer-2#L3"), dict(ref="answer-2#L2")),
            (dict(expected="窗口复核"), dict(expected="线上复核")),
            (dict(ref="answer-2#L3", expected="窗口复核"), dict(ref="answer-2#L2", expected="线上复核")),
        ):
            with self.subTest(changes=changes), patch.dict(web, changes[0]), patch.dict(desk, changes[1]):
                with self.assertRaises(WorkflowError):
                    self.revise(rules=[dict(web, id="W"), dict(desk, id="D")])
