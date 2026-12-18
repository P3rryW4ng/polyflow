"""Cross-file identity, review gates and fault evidence in the local fixture."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from common import WorkflowError

EXAMPLE = Path(__file__).resolve().parents[1] / "examples/task-graph"
with patch.object(sys, "path", [str(EXAMPLE), *sys.path]):
    import coverage_trial as trial
    import coverage_suites as suites
    from coverage_witnesses import witnesses


class CoverageTrialTests(unittest.TestCase):
    def test_discovery_and_independent_tester_input(self):
        files, plan = trial.project.project()
        self.assertEqual(plan["architecture"]["runner"]["script"], "check:tickets")
        self.assertEqual(len(plan["production_files"]), 3)
        self.assertEqual(len(plan["test_files"]), 4)
        self.assertFalse(any(name.endswith(".md") for name in files))
        request = trial.coverage.proposal(dict(payload=dict(requirement=["doc"], history={}, old_code={}),
                                               rows=[dict(id="a:1", quote="q")], changed={"secret"}))
        self.assertEqual(set(request), {"requirement","history","old_code","cases","role_contract"})
        self.assertEqual(request["cases"], {"a:1":"q"})

    def test_same_file_name_and_title_do_not_merge_two_modules(self):
        paths = ["specs/a/action.spec.ts","specs/b/action.spec.ts"]
        rows = [dict(id=p+":2", line=2, source=p, suite="s", title="t") for p in paths]
        tests = {p:(b"import { f } from './vitest-utils';\nexpect(f(true)).toBe('A');",False) for p in paths}
        self.assertEqual(len(suites.groups(rows)), 2)
        split, keys = suites.separate(tests, rows)
        self.assertEqual(len(keys), 2)
        self.assertEqual(set(split), {p.replace("action","each-action") for p in paths})

    def test_wrong_channel_citation_or_unresolved_contract_blocks_trial(self):
        data = dict(inputs=dict(a=["web"], b=["desk"]),
                    segments={"L1":"（web）改为「W」","L2":"（desk）改为「D」"})
        result = dict(state="ready", question="", question_ref="", outcomes=[
            dict(input="a", ref="L1", expected="W", reason="web"),
            dict(input="b", ref="L2", expected="D", reason="desk")])
        self.assertEqual(suites.contract(data,result)["a"]["expected"],"W")
        with self.assertRaises(WorkflowError):
            suites.contract(data, dict(result,state="needs_clarification"))
        result["outcomes"][0].update(ref="L2",expected="D")
        with self.assertRaises(WorkflowError):
            suites.contract(data,result)

    def test_missing_view_failure_or_unknown_change_cannot_trigger_updates(self):
        data = dict(core="core", routes=dict(core=dict(channel=None), widget=dict(channel="a")),
                    inputs=dict(i1=["a",True]))
        evidence = dict(failed=[["p","","core::i1"],["p","","widget::i1"]])
        targets = dict(i1=dict(expected="change"))
        self.assertEqual(suites.changes(data,targets,evidence),{"i1"})
        with self.assertRaises(WorkflowError):
            suites.changes(data,dict(i1=dict(expected="")),evidence)
        evidence["failed"].pop()
        with self.assertRaises(WorkflowError):
            suites.changes(data,targets,evidence)

    def test_mutation_must_distinguish_each_claimed_independent_protection(self):
        pair = dict(left="a",right="b",kind="independent")
        shared = dict(core={"a","b"})
        with self.assertRaises(WorkflowError):
            witnesses([pair],shared)
        self.assertEqual(witnesses([pair],dict(shared,view={"b"}))[0]["split"],["view"])
        duplicate = dict(pair,kind="duplicate")
        for failures in ({},dict(shared,view={"b"})):
            with self.assertRaises(WorkflowError):
                witnesses([duplicate],failures)
        self.assertEqual(witnesses([duplicate],shared)[0]["both"],["core"])

    def test_role_agreement_cannot_skip_an_explicit_change_or_one_layer(self):
        data = dict(core="policy", changed={"i1","i2"},
                    segments={"A":"甲改为「一」","B":"乙改为「二」","C":"其他保持不变"})
        targets = dict(i1=dict(ref="A"),i2=dict(ref="B"))
        plan = dict(decisions=[dict(action="update"),dict(action="keep")],
                    additions=[dict(endpoint="policy"),dict(endpoint="view")],
                    relations=[dict(kind="duplicate"),dict(kind="independent")])
        suites.require_trial_scope(data,targets,plan)
        with self.assertRaisesRegex(WorkflowError,"每条明确修订"):
            suites.require_trial_scope(dict(data,changed={"i1"}),dict(targets,i2=dict(ref="C")),
                                       dict(plan,additions=[]))
        for field in plan:
            for option in plan[field]:
                with self.subTest(field=field,option=option), self.assertRaises(WorkflowError):
                    suites.require_trial_scope(data,targets,dict(plan,**{field:[option]}))

    def test_replay_does_not_regenerate_missing_or_changed_results(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"status.json"
            with self.assertRaises((WorkflowError,FileNotFoundError)):
                trial.record(path,{},True)
            self.assertFalse(path.exists())
            trial.record(path,dict(saved=True),False)
            with self.assertRaises(WorkflowError):
                trial.record(path,dict(saved=False),True)

    def test_approval_must_quote_a_changed_assertion_not_a_heading_or_closing_line(self):
        meta = dict(source="spec", suite="s", title="t")
        plan = dict(decisions=[dict(case="a", action="update"), dict(case="b",action="keep")],
                    additions=[dict(id="c")],
                    layout=[dict(meta,id=k,quote=f"expect({k}).toBe('new');") for k in "abc"])
        weak = "expect(a).toContain('new');"
        control = dict(code_quote=weak)
        for index in (0, 2):
            exact = dict(code_quote="  " + plan["layout"][index]["quote"])
            trial.check_quotes(plan, exact, control, weak)
            with self.assertRaises(WorkflowError):
                trial.check_quotes(plan, exact, exact, weak)
        for invalid in ("});", "it('case', () => {", plan["layout"][1]["quote"], weak):
            with self.assertRaises(WorkflowError):
                trial.check_quotes(plan, dict(code_quote=invalid), control, weak)
