"""A tiny JVM API exercises orchestration. Native compiler tests live in the runner suite."""
import base64
from copy import deepcopy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import android_slice as flow
from common import WorkflowError, git, read, save
from lifecycle import artifacts


PLAN = dict(id="B2",quotes=[dict(ref="answer-1",quote="Double the count.")],
            goal="Double the count.",excludes="Rendering",signature="fun Item.twice(): Int",
            filename="Double.kt",blocked="")
IMPL = dict(source="package demo\nfun Item.twice(): Int = n*2\n",decision="Use the existing immutable item.")
TEST = dict(source="""package demo
import org.junit.Test
import org.junit.Assert.assertEquals
class DoubleTest {
    @Test fun two() { assertEquals(4, Item(2).twice()) }
}
""",methods=["two"],control="package demo\nfun Item.twice(): Int = n\n",fault="Returns the original count.")


class Roles:
    def __init__(self):
        self.calls=[]
        self.approve=True

    def check(self, value):
        pass

    def call(self,role,docs,schema):
        self.calls.append(dict(role=role,docs=docs))
        if role!="reviewer":
            return deepcopy(dict(coordinator=PLAN,developer=IMPL,tester=TEST)[role])
        return dict(approved=self.approve,reason="Checked argument",test_brief=[],standards_met=True,
                    checks=[dict(id="B2",passed=self.approve,reason="Covered by the executed method")],
                    change_id=docs["change_id"],evidence_id=docs["evidence_id"])


def fake_runner(sources, tests, out):
    def encoded(value):
        return base64.b64encode(value.encode()).decode()
    bad = TEST["control"] in sources.values()
    state = "failed" if bad else "passed"
    raw = ":".join(["case",encoded("demo.DoubleTest"),encoded("two"),state,
                    encoded("java.lang.AssertionError" if bad else ""),encoded("wrong" if bad else "")])
    output = f"{raw}\nend:1:1:{int(bad)}:0\n"
    for file in ("production","tests"):
        save(out/(file+".json"),dict(exit_code=0,output=""))
    save(out/"junit.json",dict(exit_code=int(bad),output=output))
    from android_kotlin_runner import _cases
    result = dict(status="test_failed" if bad else "passed",stage="junit",toolchain={"kind":"stub"},
                  executed=1,passed=int(not bad),failed=int(bad),skipped=0,
                  cases=_cases(int(bad),output),sources_sha256=flow._digest(sources),tests_sha256=flow._digest(tests))
    save(out/"result.json",result)
    return result


class SliceTests(unittest.TestCase):
    def setUp(self):
        root=Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        repo=root/"repo"
        repo.mkdir()
        git(repo,"init","-q","--template=")
        tree=git(repo,"write-tree").stdout.decode().strip()
        self.job=root/"jobs"/"test"
        self.pin=dict(pin_id="a"*64,attempt=1,module=":inventory",acceptance_ids=["B1"],
                      base_commit=tree,draft_sha256="b"*64,focus_id="B2")
        self.out=artifacts(self.job,{"_android_slice":self.pin})
        self.round=self.out/"round-1"
        self.request=dict(config=dict(workspace=str(repo)))
        self.frozen=dict(standards=dict(machine_rules=dict(max_changed_files=3,protected_paths=[])),
                         sources={"lib/src/main/java/demo/Item.kt":"package demo\ndata class Item(val n:Int)\n"},
                         contract=dict(acceptance=[dict(id="B1"),dict(id="B2",verification="test",
                             evidence=PLAN["quotes"])]),test_roots=["lib/src/test/java"])
        self.rooms=Roles()
        self.enterContext(patch("android_slice.rooms_for_job",return_value=self.rooms))
        self.enterContext(patch.object(flow,"_pinned",return_value=self.frozen))
        self.enterContext(patch("android_kotlin_runner.run",side_effect=fake_runner))
        save(self.job/"request.json",self.request)

    def finish(self):
        result=flow.resume(self.job,self.request,self.pin,None)
        save(self.job/"status.json",dict(state="finished",result=result,_android_slice=self.pin))
        return result

    def test_one_task_no_global_pass_same_sources_and_tests(self):
        result=self.finish()
        self.assertEqual("slice_passed",result["status"])
        self.assertTrue(flow.verify(self.out,result))
        self.assertEqual(["coordinator","developer","tester","reviewer"],[x["role"] for x in self.rooms.calls])
        for call in self.rooms.calls[1:]:
            self.assertEqual(self.frozen["contract"]["acceptance"],call["docs"]["prior_constraints"])
        self.assertNotIn("n*2",str(self.rooms.calls[2]["docs"]))
        self.assertNotIn("actual_patch",self.rooms.calls[2]["docs"])
        self.assertNotIn("decision",self.rooms.calls[2]["docs"])
        self.assertIn("n*2",self.rooms.calls[3]["docs"]["actual_patch"])
        self.assertNotIn(TEST["control"],self.rooms.calls[3]["docs"]["actual_patch"])
        self.assertEqual(self.rooms.calls[3]["docs"]["change_id"],result["change_id"])
        self.assertNotIn("approved",result)
        self.assertEqual(read(self.round/"candidate/result.json")["tests_sha256"],
                         read(self.round/"control/result.json")["tests_sha256"])

    def test_replaced_implementation_test_or_approval_cannot_reuse_receipt(self):
        result=self.finish()
        self.assertTrue(flow.verify(self.out,result))
        for name in ["developer.json","tester.json","control/junit.json","candidate/junit.json",
                     "binding.json","candidate/result.json","control/result.json","review.json",
                     "slice.patch","evidence.json"]:
            with self.subTest(name=name):
                path=self.round/name
                data=path.read_bytes()
                path.write_bytes(b"{}")
                self.assertFalse(flow.verify(self.out,result))
                path.write_bytes(data)
        self.assertTrue(flow.verify(self.out,result))
        self.assertFalse(flow.verify(self.out,dict(result,focus_id="B1")))

    def test_crossed_evidence_stops_before_review(self):
        def crossed(*args):
            run=fake_runner(*args)
            run["tests_sha256"]="0"*64
            return run
        with patch("android_kotlin_runner.run",side_effect=crossed):
            result=self.finish()
        self.assertEqual("blocked",result["status"])
        self.assertNotIn("reviewer",[c["role"] for c in self.rooms.calls])

    def test_invalid_scope_or_fabricated_quote_never_permits_new_work(self):
        for bad in (dict(id="B1"),dict(quotes=[dict(ref="answer-1",quote="Extra rule.")]),
                    dict(filename="../Escape.kt"),dict(filename="Item.kt")):
            with self.assertRaises(WorkflowError):
                flow._scope(self.frozen,self.pin,dict(PLAN,**bad))

    def test_unverified_negative_does_not_count(self):
        for exc in ("java.lang.IllegalStateException","java.lang.NoSuchMethodError",""):
            result=dict(status="test_failed",executed=1,failed=1,passed=0,skipped=0,
                        cases=[dict(method_name="two",status="failed",failure_type=exc)])
            with self.assertRaises(WorkflowError):
                flow._checks(result,["two"],control=True)
        with self.assertRaises(WorkflowError):
            flow._checks(dict(result,skipped=1),["two"],control=True)

    def test_unavailable_runner_reports_actual_stage_without_review(self):
        with patch("android_kotlin_runner.run", return_value=dict(
                status="blocked",stage="setup",reason="缺少 JUnit 工具包")):
            result = self.finish()
        self.assertEqual(result["status"], "blocked")
        self.assertIn("setup",result["reason"])
        self.assertIn("缺少 JUnit",result["reason"])
        self.assertNotIn("reviewer", [r["role"] for r in self.rooms.calls])

    def test_review_rejection_is_not_an_approval(self):
        self.rooms.approve=False
        result=self.finish()
        self.assertEqual("needs_changes",result["status"])
        self.assertEqual(2,sum(c["role"]=="reviewer" for c in self.rooms.calls))
        self.assertFalse(flow.verify(self.out,result))
