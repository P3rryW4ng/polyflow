"""Exercise the handoff against Git; replace only the model and Android runtime for these checks."""
import json
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

import android_maintenance as maintenance
from apply_change import apply_job
from common import WorkflowError, git, read, sha
from rooms import Rooms


class MaintenanceTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.repo = self.root / "product"
        self.repo.mkdir()
        self.job = self.root / "jobs" / "fixture-id"
        self.product = "card/src/main/java/example/Card.kt"
        self.fixture = "card/src/androidTest/java/example/CardTest.kt"
        (self.repo/self.product).parent.mkdir(parents=True)
        (self.repo/self.product).write_text('package example\nfun title() = "old"\n')
        git(self.repo,"init","--template=","-q")
        git(self.repo,"add",".")
        git(self.repo,"-c","user.name=T","-c","user.email=t@localhost","commit","-qm","base")
        self.contract = {"summary":"Update card title","questions":[],"terms":[],"bindings":[],
                         "acceptance":[{"id":"AC1","check":"New title","verification":"test"}]}
        self.config = {"workspace":str(self.repo), "input_root":str(self.repo),
                       "roles":{r:{"backend":"codex","model":"stub"} for r in ("coordinator","tester","developer","reviewer")}}
        self.request = {"config":self.config,"android_maintenance":{"module":":card","source_paths":[self.product],
                                                                  "context_paths":[]},"title":"Update card title","files":[]}
        self.calls = []
        self.device_sources = []
        self.case = "example.CardTest#showsTitle"
        self.failure_is_assertion = True
        module = types.ModuleType('adapters.android.device_runner')
        module.resolve_target = lambda *args: {"module":":card","directory":"card","variant":"debug"}
        module.run_device = self.device
        module.run_regression = lambda tree,target,out: self.receipt(out, {"status":"passed","count":1})
        patcher = patch.dict(sys.modules, {'adapters.android.device_runner':module})
        patcher.start(); self.addCleanup(patcher.stop)
        patcher = patch("android_maintenance.prepare_contract", return_value=self.contract)
        patcher.start(); self.addCleanup(patcher.stop)
        patcher = patch.object(Rooms, "call", autospec=True, side_effect=self.role)
        patcher.start(); self.addCleanup(patcher.stop)

    def receipt(self, out, row):
        out.mkdir()
        log = out/"test.log"
        log.write_text(json.dumps(row))
        return {**row, "artifacts":{"test.log":sha(log.read_bytes())}}

    def device(self, tree, target, cases, out):
        green = '="fixed"' in (tree/self.product).read_text()
        self.device_sources.append((tree/self.fixture).read_bytes())
        return self.receipt(out, {**target, "api":35, "fixture_sha256":"1"*64, "gradle_distribution":"gradle-9",
                    "status":"passed" if green else "tests_failed", "cases":{
            self.case: {"status":"passed" if green else "failed", "assertion":self.failure_is_assertion,
                        "detail":"expected new, got old" if not green else ""}}})

    def role(self, rooms, role, docs, schema):
        self.calls.append(role); rooms.calls.append({"role":role,"receipt":{"model":"stub"}})
        if role == "tester":
            return {"files":[{"path":self.fixture, "content":"package example\nclass CardTest { fun showsTitle() {} }"}],
                    "cases":[{"class_name":"example.CardTest","method_name":"showsTitle","acceptance_ids":["AC1"]}]}
        if role == "developer":
            return {"files":[{"path":self.product,"content":'package example\nfun title()="fixed"\n'}]}
        return {"approved":True,"standards_met":True,"reason":"checked","test_brief":[],"read_more":[],
                "maintenance_cost":{"status":"不适用","explanation":"No added caller choice.",
                                    "code_evidence":[],"observed":[],"inferred":[]},
                "checks":[{"id":"AC1","passed":True,"reason":"passed"}],
                **{k:docs[k] for k in ("change_id","evidence_id","commit")}}

    def run_attempt(self, number, checkpoint=None):
        return maintenance.run_android_maintenance(self.job,self.request,number,checkpoint)

    def test_pause_continue_same_test_and_commit_and_confirmed_apply(self):
        red = self.run_attempt(1)
        self.assertEqual(red["status"],"paused_before_development",red)
        self.assertEqual(self.calls,["tester"])
        self.assertFalse(red["developer_started"])
        self.assertIn(self.case,red["failed_tests"])
        out = self.job/"artifacts"
        final = self.run_attempt(2, red["checkpoint_id"])
        self.assertEqual(final["status"],"passed",final)
        self.assertEqual(self.calls,["tester","developer","reviewer"])
        self.assertEqual(self.device_sources[0],self.device_sources[1])
        self.assertEqual(read(out/"review.json")["commit"],read(out/"evidence.json")["candidate_commit"])
        self.assertEqual(git(self.repo,"status","--porcelain").stdout,b"")
        self.assertTrue(Path(final["bundle"]).is_file())
        maintenance.validate_delivery(out, final)
        changed = dict(final,candidate_commit="0"*40)
        with self.assertRaises(WorkflowError):
            maintenance.validate_delivery(out, changed)
        original = (out/maintenance.PROFILE/"attempt-001/baseline/test.log")
        log = original.read_bytes()
        original.write_text("changed")
        with self.assertRaises(WorkflowError):
            apply_job(self.config,out)
        original.write_bytes(log)
        unexpected = out/maintenance.PROFILE/"attempt-001/baseline/private.txt"
        unexpected.write_text("user-owned")
        from archive_job import _allowed,_inventory
        self.assertNotIn(unexpected.relative_to(self.job), _allowed(self.job,final,Path("artifacts")))
        with self.assertRaises(WorkflowError):
            _inventory(self.job, _allowed(self.job,final,Path("artifacts")))
        self.assertEqual(apply_job(self.config,out)["status"],"applied")

    def test_wrong_kind_of_failure_or_changed_checkpoint_blocks_developer(self):
        self.failure_is_assertion = False
        first = self.run_attempt(1)
        self.assertEqual(first["status"],"blocked",first)
        self.assertNotIn("checkpoint_id", first)
        self.failure_is_assertion = True
        paused = self.run_attempt(2)
        self.assertEqual(paused["status"],"paused_before_development",paused)
        (self.job/"artifacts/contract.json").write_text("{}")
        result = self.run_attempt(3,paused["checkpoint_id"])
        self.assertEqual(result["status"],"blocked")
        self.assertNotIn("developer",self.calls)
