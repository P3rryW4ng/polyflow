"""Full control flow on synthetic rules, independent of any real product or its IDs."""
import base64
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import android_batch as batch
from android_batch_plan import validate
from common import WorkflowError, git, save, read
from lifecycle import artifacts


def kt(body):
    return "package demo\n" + body + "\n"


def spec(name, expression):
    return kt(f"""import org.junit.Test
import org.junit.Assert.assertTrue
class {name} {{ @Test fun boundary() {{ assertTrue({expression}) }} }}""")


def plan():
    rows = [dict(id=k, category=c, reason="Local proof" if c=="offline" else "Outside the pure rules",
                 ref="doc",quote="Rule for "+k,remaining="External work" if c=="protocol" else "")
            for k,c in [("old","covered"),("A","offline"),("B","offline"),("C","protocol"),
                        ("D","integration"),("E","decision"),("F","covered")]]
    tasks = [dict(id="T2",acceptance_ids=["B"],goal="Double and compare",excludes="Remote store",
                  filename="Compare.kt",api="fun large(n:Int): Boolean",mode="implement",depends_on=["T1"]),
             dict(id="T1",acceptance_ids=["A"],goal="Double input",excludes="Remote store",
                  filename="Double.kt",api="fun twice(n:Int): Int",mode="implement",depends_on=[])]
    return dict(coverage=rows,tasks=tasks)


class Roles:
    def __init__(self):
        self.calls = []
        self.meter = None
        self.scope = None
        self.plan = plan()
        self.revise = False

    def check(self, result):
        pass

    def call(self, role, docs, schema):
        receipt = dict(backend="fake",thread_id=str(len(self.calls)),role=role,model="demo",
                       environment_access=False,reachable_mcp_services=0,input_documents=sorted(docs))
        self.calls.append(dict(role=role,task=self.scope,inputs=sorted(docs),backend="fake",
                               foreign_markers=0,receipt=receipt))
        if role=="coordinator":
            return self.plan
        if role=="developer":
            source = "fun twice(n:Int): Int = n*2" if self.scope=="T1" else "fun large(n:Int): Boolean = twice(n)>1"
            if docs.get("correction"):
                source = source.replace("n*2","n + n")
            return dict(source=kt(source),decision="Only implement the quoted pure rule")
        if role=="tester":
            name = docs["task"]["test_class"]
            wrong = ("fun twice(n:Int): Int = n" if self.scope=="T1"
                     else "fun large(n:Int): Boolean = twice(n)>2")
            return dict(source=spec(name,"twice(1)==2" if self.scope=="T1" else "large(1)"),
                        methods=["boundary"],control=kt(wrong),fault="Wrong boundary")
        self.last_review = docs
        ok = not self.revise
        self.revise = False
        return dict(approved=ok,standards_met=ok,reason="Checked all tests and external dependencies",
                    fixes=[] if ok else [dict(task_id="T1",role="developer",reason="Revise only T1")],
                    test_brief=[],change_id=docs["change_id"],evidence_id=docs["evidence_id"],
                    checks=[dict(id=k,passed=ok,reason="Verified "+k) for k in ("T1","T2")])


class BatchTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        repo = root/"repo"
        repo.mkdir()
        git(repo,"init","-q","--template=")
        self.pin = dict(pin_id="a"*64,attempt=1,module=":lib",prior_change_id="b"*64,
                        base_commit=git(repo,"write-tree").stdout.decode().strip())
        self.job = root/"jobs"/"batch"
        self.out = artifacts(self.job,{"_android_batch":self.pin})
        self.request = dict(config=dict(workspace=str(repo)))
        self.repo = repo
        save(self.job/"request.json",self.request)
        save(self.out.parents[1]/"prior-status.json",{})
        criteria = [dict(id=r["id"],verification="policy" if r["id"]=="F" else "test",
                         evidence=[dict(ref=r["ref"],quote=r["quote"])]) for r in plan()["coverage"]]
        self.frozen = dict(contract=dict(acceptance=criteria), test_roots=["lib/src/test/java"],
                           standards=dict(machine_rules=dict(protected_paths=[],max_changed_files=6)),
                           sources={"lib/src/main/java/demo/Old.kt":kt("fun old(): Boolean = true")},
                           tests={"lib/src/test/java/demo/OldTest.kt":spec("OldTest","old()")},
                           prior_cases=[dict(name="demo.OldTest.boundary")], prior_plan={"id":"old"},plan={})
        self.rooms = Roles()
        self.enterContext(patch("android_batch.load",return_value=self.frozen))
        self.enterContext(patch("android_batch.rooms_for_job",return_value=self.rooms))
        self.fail_full = False

    def simulate(self):
        self.enterContext(patch("android_kotlin_runner._tools",return_value=(None,"21.0.10",{})))
        def compile(work,java,jars,files,tests=False):
            if tests:
                self.classes = [Path(p).stem for p in files]
            else:
                self.fault = any(s.endswith(("= n\n","twice(n)>2\n")) for s in files.values())
            return 0,""
        def suite(*args):
            enc = lambda s:base64.b64encode(s.encode()).decode()
            bad = self.fault or (self.fail_full and len(self.classes)>1)
            rows = []
            for i,c in enumerate(self.classes):
                error = bad and i==0
                rows.append(":".join(["case",enc("demo."+c),enc("boundary"),"failed" if error else "passed",
                                      enc("java.lang.AssertionError" if error else ""),enc("")]))
            return int(bad),"\n".join(rows+[f"end:{len(rows)}:{len(rows)}:{int(bad)}:0"])
        self.enterContext(patch("android_kotlin_runner._compile",side_effect=compile))
        self.enterContext(patch("android_kotlin_runner._suite",side_effect=suite))

    def run_job(self):
        report = batch.resume(self.job,self.request,self.pin,None)
        ledger = [dict(role=r["role"],task=r["task"],status="succeeded",model="demo",usage=None)
                  for r in self.rooms.calls]
        save(self.job/"status.json",dict(state="finished",result=report,_android_batch=self.pin,
                                         _meter=dict(calls=ledger,history=[dict(end=0)])))
        return report

    def test_reject_incomplete_forged_cycle_or_wrong_owner(self):
        for mutation in (lambda p:p["coverage"].pop(),
                         lambda p:p["coverage"].append(p["coverage"][0]),
                         lambda p:p["coverage"][1].update(quote="Invented"),
                         lambda p:p["coverage"][3].update(category="covered"),
                         lambda p:p["tasks"][1].update(depends_on=["T2"]),
                         lambda p:p["tasks"][0].update(depends_on=["T9"]),
                         lambda p:p["tasks"][1].update(acceptance_ids=["C"]),
                         lambda p:p["tasks"][0].update(filename="Old.kt"),
                         lambda p:p["tasks"][0].update(filename="../Outside.kt"),
                         lambda p:p["tasks"].pop(),
                         lambda p:p["tasks"][0].update(filename="Double.kt")):
            p = plan()
            mutation(p)
            with self.subTest(p=p),self.assertRaises(WorkflowError):
                validate(p,self.frozen,self.repo,self.pin)

    def test_policy_cannot_be_implemented_as_a_business_rule(self):
        self.frozen["contract"]["acceptance"][1]["verification"] = "policy"
        result = self.run_job()
        self.assertEqual(result["status"],"blocked")
        self.assertEqual({"coordinator"},{r["role"] for r in self.rooms.calls})

    def test_no_independent_work_no_approval(self):
        self.rooms.plan["tasks"] = []
        for row in self.rooms.plan["coverage"]:
            if row["category"] == "offline":
                row["category"] = "protocol"
        report = self.run_job()
        self.assertEqual(report["status"],"blocked")
        self.assertEqual(len(report["coverage"]),7)
        self.assertEqual(len(self.rooms.calls),1)

    def test_order_scope_rework_and_stale_approval(self):
        self.simulate()
        self.rooms.revise = True
        report = self.run_job()
        self.assertEqual(report["status"],"batch_passed")
        self.assertEqual(report["iteration"],2)
        self.assertTrue(batch.verify(self.out,report))
        self.assertEqual([c["task"] for c in self.rooms.calls if c["role"]=="developer"],["T1","T2","T1"])
        testers = [c for c in self.rooms.calls if c["role"]=="tester"]
        self.assertEqual(len(testers),2)
        self.assertFalse(any(set(c["inputs"])&{"decision","actual_patch","developer"} for c in testers))
        self.assertEqual(report["tests"],dict(passed=3,executed=3,failed=0,skipped=0))
        self.assertNotIn("twice(n)>2", self.rooms.last_review["actual_patch"])
        self.assertNotEqual(read(self.out/"round-1/review.json")["change_id"],report["change_id"])
        folder = self.out/"round-2"
        for rel in ("regression/result.json","evidence.json","batch.patch","review.json","T1/trial-1/inputs.json",
                    "T2/trial-1/control/junit.json","binding.json","../plan.json"):
            p = folder/rel
            body = p.read_bytes()
            p.write_bytes(body+b"X")
            self.assertFalse(batch.verify(self.out,report),rel)
            p.write_bytes(body)
        self.assertTrue(batch.verify(self.out,report))

    def test_existing_rule_only_gets_tests(self):
        self.simulate()
        self.rooms.plan["tasks"][1].update(mode="test_existing",filename="Double.kt")
        self.frozen["sources"]["lib/src/main/java/demo/Double.kt"] = kt("fun twice(n:Int): Int = n*2")
        result = self.run_job()
        self.assertEqual(result["status"], "batch_passed")
        self.assertEqual([r["task"] for r in self.rooms.calls if r["role"]=="developer"], ["T2"])

    def test_frozen_behavior_fails_once_without_rewriting_test(self):
        self.simulate()
        self.rooms.plan["tasks"][1].update(mode="test_existing",filename="Double.kt")
        self.frozen["sources"]["lib/src/main/java/demo/Double.kt"] = kt("// legacy\nfun twice(n:Int): Int = n")
        result = self.run_job()
        self.assertEqual(result["status"],"blocked")
        self.assertEqual([r["role"] for r in self.rooms.calls],["coordinator","tester"])
        self.assertTrue((self.out/"round-1/T1/trial-1/candidate/result.json").is_file())

    def test_review_with_outstanding_tests_cannot_pass(self):
        self.simulate()
        call = self.rooms.call
        def conflicting(role, docs, schema):
            response = call(role,docs,schema)
            if role == "reviewer":
                response["test_brief"] = ["Missing boundary"]
            return response
        self.rooms.call = conflicting
        self.assertEqual(self.run_job()["status"],"blocked")

    def test_identical_threads_or_missing_review_call_invalidate_approval(self):
        self.simulate()
        report = self.run_job()
        self.assertTrue(batch.verify(self.out,report))
        path = self.out/"calls.json"
        calls = read(path)
        calls[-1]["receipt"]["thread_id"] = calls[0]["receipt"]["thread_id"]
        save(path,calls)
        self.assertFalse(batch.verify(self.out,report))
        save(path,calls[:-1])
        self.assertFalse(batch.verify(self.out,report))

    def test_aggregate_failure_stops_review(self):
        self.simulate()
        self.fail_full = True
        report = self.run_job()
        self.assertEqual(report["status"],"blocked")
        self.assertEqual(report["failed_stage"],"regression")
        self.assertNotIn("reviewer",[r["role"] for r in self.rooms.calls])

    @unittest.skipUnless(os.environ.get("POLYFLOW_RUN_KOTLIN_TESTS")=="1","Requires macOS sandbox and pinned JVM")
    def test_offline_batch_with_real_compiler(self):
        report = self.run_job()
        self.assertEqual(report["status"],"batch_passed",report["reason"])
        self.assertTrue(batch.verify(self.out,report))
        self.assertEqual(report["tests"]["passed"],3)
