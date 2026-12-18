"""Reconcile shared business inputs across direct calls and channel-specific views."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from common import WorkflowError

EXAMPLE = Path(__file__).resolve().parents[1] / "examples/task-graph"
with patch.object(sys, "path", [str(EXAMPLE), *sys.path]):
    from module_coverage import reconcile


class ModuleCoverageTests(unittest.TestCase):
    def setUp(self):
        inputs = dict(i1=["web", "expired", True], i2=["web", "expired", False])
        rows = []
        for source, call in (("a", "f('web', 'expired', true)"), ("b", 'f("web", "expired", true)')):
            rows.append(dict(id=f"{source}:1", source=source, endpoint="core", line=1,
                             args=inputs["i1"], normalized=inputs["i1"], expected="old",
                             call=call, quote=f'expect({call}).toBe("old");', suite="s", title="t"))
        rows.append(dict(id="c:1", source="c", endpoint="view", line=1,
                         args=["expired", False], normalized=inputs["i2"], expected="页面｜old",
                         call='g("expired", false)', quote='expect(g("expired", false)).toBe("页面｜old");',
                         suite="s", title="t"))
        self.data = dict(rows=rows, inputs=inputs, changed={"i1"},
                         endpoints=dict(a="core", b="core", c="view"),
                         routes=dict(core=dict(name="f", channel=None, prefix=""),
                                     view=dict(name="g", channel="web", prefix="页面｜")))
        self.targets = dict(i1=dict(ref="L9", expected="new"), i2=dict(ref="L3", expected=""))
        self.plan = dict(
            decisions=[
                dict(case="a:1", action="update", expected="new", ref="L9", reason="线上票文案变更"),
                dict(case="b:1", action="update", expected="new", ref="L9", reason="相同调用同步更新"),
                dict(case="c:1", action="keep", expected="页面｜old", ref="L3", reason="活动未取消"),
            ],
            additions=[dict(id="new1", source="c", when=["expired", "true"], title="取消时的线上票",
                            expected="页面｜new", ref="L9", reason="页面缺少取消场景")],
            relations=[
                dict(left="a:1", right="b:1", kind="duplicate", reason="同一入口和实参"),
                dict(left="a:1", right="new1", kind="independent", reason="页面另有前缀"),
                dict(left="b:1", right="new1", kind="independent", reason="页面另有前缀"),
            ])

    def test_updates_both_direct_calls_and_adds_only_the_missing_view(self):
        result = reconcile(self.data, self.targets, self.plan)
        self.assertCountEqual(result["changes"], [
            dict(source=row["source"], line=1, before=row["quote"], after=f'expect({row["call"]}).toBe("new");')
            for row in self.data["rows"][:2]
        ])
        addition, = result["additions"]
        self.assertEqual((addition["id"], addition["source"], addition["args"], addition["expected"]),
                         ("new1", "c", ["expired", True], "页面｜new"))
        self.assertEqual(result["relations"], self.plan["relations"])

    def test_neither_duplicate_can_be_skipped_or_left_stale(self):
        decisions = self.plan["decisions"]
        for index in (0, 1):
            stale = dict(decisions[index], action="keep", expected="old")
            for replacement in ([], [stale]):
                edited = decisions[:index] + replacement + decisions[index + 1:]
                with self.subTest(index=index, replacement=replacement), self.assertRaises(WorkflowError):
                    reconcile(self.data, self.targets, dict(self.plan, decisions=edited))

    def test_direct_calls_do_not_cover_the_view_even_with_consistent_relations(self):
        plan = dict(self.plan, additions=[], relations=self.plan["relations"][:1])
        with self.assertRaises(WorkflowError):
            reconcile(self.data, self.targets, plan)

    def test_migrating_together_cannot_hide_conflicting_old_labels(self):
        row = self.data["rows"][1]
        row.update(expected="different", quote=row["quote"].replace("old", "different"))
        with self.assertRaises(WorkflowError):
            reconcile(self.data, self.targets, self.plan)

    def test_changed_set_must_agree_with_actual_edits(self):
        plan = dict(self.plan, additions=[], relations=self.plan["relations"][:1])
        with self.assertRaises(WorkflowError):
            reconcile(dict(self.data, changed=set()), self.targets, plan)

    def test_view_requires_its_own_signature_and_prefix(self):
        addition, = self.plan["additions"]
        for change in (dict(when=["web", "expired", "true"]), dict(expected="new"), dict(ref="L3")):
            with self.subTest(change=change), self.assertRaises(WorkflowError):
                reconcile(self.data, self.targets, dict(self.plan, additions=[dict(addition, **change)]))

    def test_view_cannot_be_reported_as_a_duplicate(self):
        self.plan["relations"][1]["kind"] = "duplicate"
        with self.assertRaises(WorkflowError):
            reconcile(self.data, self.targets, self.plan)

    def test_unchanged_input_cannot_borrow_the_new_label(self):
        self.plan["decisions"][2].update(action="update", expected="页面｜new")
        with self.assertRaises(WorkflowError):
            reconcile(self.data, self.targets, self.plan)
