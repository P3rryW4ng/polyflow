"""A second answer may target an input with no historical assertion."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from common import WorkflowError

EXAMPLE = Path(__file__).resolve().parents[1] / "examples/task-graph"
with patch.object(sys, "path", [str(EXAMPLE), *sys.path]):
    from rule_contract import points
    import rule_gap
    import rule_round
    import rule_verify
    from rule_round import revise


def historical_row(channel, line):
    call = f"refundLabel('{channel}', 'expired', true)"
    return dict(id=channel, title=channel, args=[channel, "expired", True], source="refund.spec.ts", line=line,
                call=call, expected="申请复核", quote=f'expect({call}).toBe("申请复核");')


class RuleGapTests(unittest.TestCase):
    def setUp(self):
        inputs = points(dict(parameters=[dict(values=["web", "desk"]),
                                         dict(values=["active", "used", "expired"]),
                                         dict(values=[False, True])]))
        self.data = dict(inputs=inputs, rows=[historical_row("web", 8)])
        outcomes = {tag: dict(ref="doc#L3", expected="") for tag in inputs}
        for tag in ("i6", "i12"):
            outcomes[tag] = dict(ref="answer-1", expected="申请复核")
        self.prior = dict(state="ready", outcomes=outcomes)
        self.answer = "仅活动取消时的窗口过期未核销票替代原第 9 行和第一次答复，改为「窗口复核」。"
        when = ["desk", "expired", "true"]
        self.plan = dict(state="replace", scope=[when], supersedes=["doc#L9", "answer-1"],
                         expected="窗口复核", reason="只修订窗口票")
        rule = dict(id="R", when=when, ref="answer-2", expected="窗口复核", reason="第二次答复指定")
        self.tester = dict(state="ready", question="", question_ref="", rules=[rule], decisions=[])
        self.gap = dict(when=when, rule="R", title="窗口过期票", reason="历史断言只覆盖线上票")

    def revise(self, **fields):
        return revise(self.data, self.prior, self.answer, self.plan, "doc#L9", dict(self.tester, **fields))

    def test_adds_only_the_missing_input_and_keeps_history(self):
        verdict = self.revise(additions=[self.gap])
        addition, = verdict["additions"]
        self.assertEqual((addition["input"], addition["title"], addition["expected"], addition["ref"]),
                         ("i12", "窗口过期票", "窗口复核", "answer-2"))
        self.assertEqual(verdict["changes"], [])
        self.assertEqual(verdict["decisions"], [dict(case="web", input="i6", ref="answer-1",
                                                    action="keep", before="申请复核", after="申请复核")])

    def test_tester_must_identify_each_gap_once(self):
        with self.assertRaises(WorkflowError):
            self.revise()
        for additions in ([], [self.gap, dict(self.gap, title="另一标题")],
                          [self.gap, dict(self.gap, when=["desk", "expired", "false"])]):
            with self.subTest(additions=additions), self.assertRaises(WorkflowError):
                self.revise(additions=additions)

    def test_gap_requires_exact_arguments_a_matching_rule_and_a_title(self):
        for change in (dict(when=["*", "expired", "true"]), dict(rule="unknown"),
                       dict(title=" "), dict(reason="")):
            with self.subTest(change=change), self.assertRaises(WorkflowError):
                self.revise(additions=[dict(self.gap, **change)])

    def test_existing_assertion_must_be_updated_without_adding_a_duplicate(self):
        self.data["rows"].append(historical_row("desk", 9))
        self.tester["decisions"] = [dict(case="desk", action="update", rule="R", reason="窗口票改文案")]
        verdict = self.revise()
        self.assertFalse(verdict.get("additions"))
        change, = verdict["changes"]
        self.assertEqual(change["line"], 9)
        self.assertEqual(change["after"], change["before"].replace("申请复核", "窗口复核"))
        with self.assertRaises(WorkflowError):
            self.revise(additions=[self.gap])

    def test_same_blind_inventory_whether_or_not_a_gap_exists(self):
        rows = self.data["rows"]
        with patch.object(rule_round, "role_call") as call:
            for linked in (False, True):
                if linked:
                    rows.append(historical_row("desk", 9))
                updates = [dict(case="desk", action="update", rule="R", reason="第二答复")]
                call.side_effect = [self.plan, dict(self.tester, decisions=updates if linked else [],
                                                   additions=[] if linked else [self.gap])]
                rule_round.collect(None, self.data, Path("unused"), self.prior, "doc#L9", {},
                                   dict(question="哪个渠道？", parent="p"), dict(answer=self.answer),
                                   replay=False)
                _, _, _, role, payload, schema = call.call_args.args
                self.assertEqual(role, "tester")
                self.assertEqual(set(payload), {"cases", "question", "answer", "role_contract"})
                self.assertEqual(payload["cases"], {r["id"]: r["quote"] for r in rows})
                self.assertEqual(schema, rule_gap.COVERAGE)

    def test_missing_case_must_fail_alone_before_development(self):
        verdict = self.revise(additions=[self.gap])
        old = b"describe('suite', () => {\n});\n"
        path = "refund.spec.ts"
        self.data.update(tests={path: (old, False)}, payload=dict(signature=dict(name="refundLabel")),
                         cases={"web": (path, "suite", "web")}, binding={}, runner=None, code={})
        row = dict(title=self.gap["title"], suite="suite", expected="窗口复核",
                   args=["desk", "expired", True])
        old_case = [path, "suite", "web"]
        new_case = [path, "suite", row["title"]]
        with tempfile.TemporaryDirectory() as tmp, patch.object(rule_gap, "HistoryRunner") as runner:
            run = runner.return_value.run
            def prove():
                rule_gap.prove_gap(self.data, verdict, Path(tmp)/"red",
                                   lambda *_: [*self.data["rows"], row], replay=False)
            for failures in ([], [old_case], [old_case, new_case]):
                run.return_value = {"failed": failures}
                with self.assertRaises(WorkflowError):
                    prove()
                self.assertNotIn("augmented", self.data)
            run.return_value = {"failed": [new_case]}
            prove()
            body = run.call_args.args[2][path][0].decode()
            self.assertIn('expect(refundLabel("desk", "expired", true)).toBe("窗口复核");', body)
            self.assertEqual(self.data["augmented"]["new_cases"], {tuple(new_case)})

    def test_no_approval_can_authorize_missing_or_weaker_test(self):
        verdict = self.revise(additions=[self.gap])
        path = "refund.spec.ts"
        old = b"describe('suite', () => {\n});\n"
        self.data.update(tests={path: (old, False)}, payload=dict(signature=dict(name="refundLabel")))
        exact = rule_gap.append_cases(self.data, verdict)
        weak = {path: (exact[path][0].replace(b".toBe(", b".toContain("), False)}
        reviews = dict(exact=dict(approved=True), control=dict(approved=False, code_quote="weak"))
        for wrong in (weak, self.data["tests"]):
            with self.assertRaises(WorkflowError):
                rule_verify.acceptance(self.data, verdict, dict(exact=wrong, control=weak),
                                       dict(after="weak"), reviews)
        addition = 'expect(refundLabel("desk", "expired", true)).toBe("窗口复核");'
        for quote in ("});", 'it("窗口过期票", () => {'):
            reviews["exact"]["code_quote"] = quote
            with self.assertRaisesRegex(WorkflowError, "精确断言"):
                rule_verify.acceptance(self.data, verdict, dict(exact=exact, control=weak),
                                       dict(before=addition, after="weak"), reviews)
