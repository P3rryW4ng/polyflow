"""Guard the separation between generation, independent checks and holdout scoring."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from common import WorkflowError, read, save
from mutation_testing import Mutation

EXAMPLE = Path(__file__).resolve().parents[1]/"examples/task-graph"
with patch.object(sys, "path", [str(EXAMPLE), *sys.path]):
    from blind_generate import digest, LIMIT, propose, RISK, snapshot_digest
    from blind_scan import qualify, read_frozen, validate
    from blind_reveal import matches, reveal
    from blind_supplement import make_request


class BlindTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name)
        self.path = "src/dispatch/label.py"
        self.original = {self.path:"def render(days):\n    return days\n"}

    def test_only_known_api_and_safe_expressions(self):
        for body in ("def render(days): return open('file')", "def render(): return None",
                     "import json\ndef render(days): return days", "def render(days): return days.__class__"):
            with self.subTest(body=body), self.assertRaises(WorkflowError):
                validate(self.path,body,self.original)
        with self.assertRaises(WorkflowError):
            validate("tests/test_case.py", self.original[self.path], self.original)
        validate(self.path,"def render(days): return 1 if days == 0 else days",self.original)

    def test_tester_receives_observed_gap_only(self):
        fault = Mutation("k",self.path,b"other-source","A1","unverified claim")
        contract = dict(acceptance=[dict(id=key,verification="test") for key in ("A1","B1")])
        group = dict(tests={"tests/test_case.py":(b"public",False)},
                     project=dict(profile="python-unittest",test_roots=["tests"]))
        payload = make_request(group, contract, {}, [fault], {"k":{"failures":["label_3_word"]}})
        self.assertEqual(payload["contract"]["acceptance"],contract["acceptance"][:1])
        self.assertIn("天数 3", str(payload))
        for hidden in ("other-source","unverified claim","B1"):
            self.assertNotIn(hidden,str(payload))

    def test_same_symptom_and_identical_output_are_distinct_metrics(self):
        reference = dict(path=self.path,failures=["word"],trace=["a"],status="valid")
        cases = {"a":reference, "b":dict(reference,trace=["b"]),
                 "c":dict(reference,path="another.py"), "d":dict(status="unverified")}
        stats=matches({"old":reference},cases)
        self.assertEqual((stats["valid"],stats["behaviors"],stats["traces"]),(3,2,3))
        self.assertEqual(stats["same_failures"]["old"],["a","b"])
        self.assertEqual(stats["same_trace"]["old"],["a"])

    def test_frozen_input_and_proposal_changes_stop_experiment(self):
        out=self.folder
        docs=dict(candidate=self.original)
        changed={self.path:[2]}
        save(out/"settings.json", dict(public=digest(docs),coordinates=digest(changed),risk_prompt=RISK,limit=LIMIT))
        save(out/"coordinates.json",changed)
        save(out/"public.json",docs)
        with patch("builtins.print"):
            propose(out,"syntax")
        self.assertTrue(read_frozen(out,"syntax"))
        save(out/"syntax/proposals.json",dict(samples=[]))
        with self.assertRaises(WorkflowError):
            read_frozen(out,"syntax")
        save(out/"public.json",dict(candidate={}))
        with self.assertRaises(WorkflowError):
            propose(out,"risk")
        save(out/"sealed.json",{})
        with self.assertRaises(WorkflowError):
            reveal(None,out,None,None)

    def test_challenge_rejects_foreign_tests_before_dispatch(self):
        docs = dict(candidate=self.original)
        save(self.folder/"settings.json", dict(public=digest(docs),coordinates=digest({}),risk_prompt=RISK,
                                              limit=LIMIT,tests={"serial":snapshot_digest({})}))
        save(self.folder/"public.json",docs)
        save(self.folder/"coordinates.json",{})
        with self.assertRaises(WorkflowError):
            propose(self.folder,"risk",suite="serial",complete_tests={"tests/test_x.py":(b"foreign",False)})

    @unittest.skipUnless(sys.platform=="darwin" and Path("/usr/bin/sandbox-exec").is_file(),
                         "Needs the macOS isolated unittest runner")
    def test_equivalent_and_broken_proposals_do_not_inflate_detection(self):
        code = {"src/dispatch/__init__.py": (b"",False),
                self.path: ('def render(days): return "今天发货" if days == 0 else f"{days} 天后发货"'.encode(),False)}
        for api,prefix in (("listing","列表｜"),("detail","详情｜")):
            code["src/dispatch/"+api+".py"] = (('from . import label\n'
                f'def render(days): return "{prefix}" + label.render(days)').encode(),False)
        def proposal(value):
            return dict(path=self.path,operator="example",reason="example",content="def render(days): "+value)
        rows=dict(wrong=proposal("return 'x'"),alias=proposal('return "x"'),
                  equivalent=proposal('return f"{days} 天后发货" if days != 0 else "今天发货"'),
                  broken=proposal("return ("),crash=proposal("return missing_name"))
        faults,audit=qualify(code,rows,self.folder)
        self.assertEqual([v.key for v in faults],["wrong"])
        self.assertEqual([v["status"] for v in audit.values()],
                         ["valid","duplicate","unverified","invalid","runtime_error"])
