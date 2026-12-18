"""Verify actual Git/plain-folder delivery, permission routing and traceability gates."""
import shutil
import sys
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from common import HERE, ROLES, WorkflowError, read, save, sha, git
from apply_change import apply_job
from rooms import Rooms
from workflow import validate_contract, check_review, run_job, changes_for, expected_cases, executed_case_statuses
from policy import enforce
from workspace import view


class RulesTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name).resolve()
        self.repo=self.root/"workspace"
        shutil.copytree(HERE/"sample-project",self.repo,ignore=shutil.ignore_patterns(".git","__pycache__"))
        self.roles={r:{"backend":"codex","model":"unit-model"} for r in ROLES}
        self.config={"workspace":str(self.repo),"input_root":str(HERE/"sample-inputs"),"roles":self.roles}
        self.out=self.root/"jobs/a/artifacts"

    def test_all_pairwise_private_reads_are_checked(self):
        rooms=Rooms(self.repo,self.roles)
        self.assertEqual((sum(d["allowed"] for d in rooms.audit),len(rooms.audit)),(4,16))
        with self.assertRaises(WorkflowError):rooms.check({"result":rooms.read_note("tester","tester")["text"]})
        with self.assertRaises(PermissionError):rooms.read_note("reviewer","coordinator")

    def test_contract_and_gates_refuse_stale_evidence_and_unresolved_sources(self):
        d=[{"name":"附件","segments":[{"id":"doc#A1","text":"需求"}]}]
        c=dict(summary="功能",terms=[],acceptance=[dict(id="A",check="验证",refs=["fake"])],questions=[],bindings=[])
        with self.assertRaises(WorkflowError):validate_contract(c,d)
        c["acceptance"][0]["refs"]=["doc#A1"];validate_contract(c,d)
        v=dict(approved=True,standards_met=True,reason="ok",checks=[dict(id="A",passed=True,reason="x")],change_id="x",evidence_id="old")
        with self.assertRaises(WorkflowError):check_review(v,c,"x","new")
        with self.assertRaises(WorkflowError):expected_cases({"cases":[{"source":"tests/t.py","method_name":"test_x","acceptance_ids":["Z"]}]},{"tests/t.py":"x"},c["acceptance"])

    def test_new_test_may_not_claim_a_project_rule_as_its_only_behavior(self):
        requirements = [{"id":"B", "verification":"test"}, {"id":"R", "verification":"review"}]
        cases = [{"source":"tests/t.py", "method_name":"test_expected", "acceptance_ids":["B"]},
                 {"source":"tests/t.py", "method_name":"test_extra_feature", "acceptance_ids":["R"]}]
        with self.assertRaises(WorkflowError):
            expected_cases({"cases":cases}, {"tests/t.py":"x"}, requirements)

    def test_unittest_matches_qualified_methods_without_conflating_two_classes(self):
        source = "tests/test_counts.py"
        method = "test_zero"
        cases = [{"source":source,"method_name":method,"class_name":"test_counts.First","status":"passed"},
                 {"source":source,"method_name":method,"class_name":"test_counts.Second","status":"failed"}]
        actual = executed_case_statuses(cases,"python-unittest")
        self.assertEqual(actual[(source,"First.test_zero")],"passed")
        self.assertEqual(actual[(source,"test_counts.Second.test_zero")],"failed")
        self.assertNotIn((source,method),actual)
        self.assertNotIn((source,"Other.test_zero"),actual)

    def test_protected_paths_and_test_ownership(self):
        with self.assertRaises(WorkflowError):enforce({"protected_paths":["src/locked/*"],"max_changed_files":2},["src/locked/a.py"])
        plan={"production_roots":["."],"test_roots":["tests"],"production_files":["m.py"],"test_files":["tests/test_old.py"],"profile":"python-unittest"}
        for role,path in (("developer","tests/helper.py"),("tester","m.py"),("tester","tests/test_old.py")):
            with self.assertRaises(WorkflowError):changes_for({"files":[dict(path=path,content="something\n")]},role,plan,{"tests/test_old.py":(b"old",False)})

    def run_product(self, adjust=None, *, meter=None):
        path="src/dispatch/labels.py"; test="tests/test_today.py"
        def call(backend,model,role,doc,schema):
            if role=="coordinator":
                val=dict(summary="0 显示今天",terms=[],questions=[],bindings=[],acceptance=[dict(id="A",verification="test",verification_hint="0 显示今天",evidence=[dict(ref="chat",quote="0 显示今天")])])
            elif role=="developer":
                val=dict(files=[dict(path=path,content='def shipping_label(days: int) -> str:\n    return "今天" if days == 0 else "已过期" if days < 0 else f"{days} 天后"\n')])
            elif role=="tester":
                self.assertNotIn("sources",doc)
                val=dict(files=[dict(path=test,content="import unittest\nfrom dispatch.labels import shipping_label\nclass Today(unittest.TestCase):\n    def test_today(self):\n        self.assertEqual(shipping_label(0), '今天')\n")],cases=[dict(source=test,method_name="test_today",acceptance_ids=["A"])])
            else:
                val=dict(test_brief=[],approved=True,standards_met=True,reason="OK",checks=[dict(id="A",passed=True,reason="OK")],change_id=doc["change_id"],evidence_id=doc["evidence_id"])
                val["maintenance_cost"] = {"status":"不适用","explanation":"No added caller choice.",
                                           "code_evidence":[],"observed":[],"inferred":[]}
            return (adjust(role,doc,val) if adjust else val),{"unit_test":True}
        def checks(snapshot,plan,out):
            out.mkdir(parents=True)
            green="今天" in (snapshot/path).read_text()
            raw=out/"unittest.json";save(raw,{"unit_test":True})
            return dict(status="passed" if green else "tests_failed",executed=1,failures=int(not green),skipped=0,
                        cases=[dict(class_name="Today",source=test,method_name="test_today",status="passed" if green else "failed")],
                        case_artifact=raw.name,case_artifact_sha256=sha(raw.read_bytes()))
        with patch("providers.call_role",side_effect=call),patch("workflow.run_checks",side_effect=checks):
            result=run_job(self.config,"0 显示今天",[],self.out,meter=meter)
        self.assertEqual(result["status"],"passed",result)
        return test

    def test_plain_folder_real_patch_then_idempotent(self):
        test=self.run_product()
        self.assertEqual(apply_job(self.config,self.out)["status"],"applied")
        self.assertFalse((self.repo/".git").exists())
        self.assertTrue((self.repo/test).is_file())
        self.assertEqual(apply_job(self.config,self.out)["status"],"already_applied")

    def test_manually_edited_folder_refuses_apply(self):
        self.run_product()
        (self.repo/"src/dispatch/labels.py").write_text("manual change")
        with self.assertRaises(WorkflowError):apply_job(self.config,self.out)

    def test_git_worktree_real_patch_without_staging(self):
        git(self.repo,"init","-q");git(self.repo,"add",".")
        git(self.repo,"-c","user.name=Sample","-c","user.email=demo@localhost","commit","-qm","base")
        self.run_product()
        self.assertEqual(apply_job(self.config,self.out)["status"],"applied")
        self.assertFalse(git(self.repo,"diff","--cached","--name-only").stdout)

    def test_cannot_apply_changed_review(self):
        self.run_product()
        save(self.out/"review.json",{"approved":True})
        with self.assertRaises(WorkflowError):apply_job(self.config,self.out)

    def test_legacy_snapshot_rejects_changed_patch_even_with_refreshed_manifest(self):
        from common import canonical
        from delivery import delivery_summary
        self.run_product()
        report = read(self.out/"report.json")
        evidence = read(self.out/"evidence.json")
        review = read(self.out/"review.json")
        self.assertEqual(evidence.pop("patch_sha256"), report["patch_sha256"])
        # v0.1.4 Python receipts carried the digest inside change_id.
        review["evidence_id"] = report["evidence_id"] = sha(canonical(evidence))
        for name, data in (("review.json",review),("evidence.json",evidence)):
            save(self.out/name,data)
            report["artifact_sha256"][name] = sha((self.out/name).read_bytes())
        self.assertEqual(delivery_summary(self.out,report)["acceptance_subject"]["candidate_id"],
                         report["change_id"])
        patch_path = self.out/"change.patch"
        patch_path.write_bytes(patch_path.read_bytes() + b"\n")
        report["artifact_sha256"]["change.patch"] = report["patch_sha256"] = sha(patch_path.read_bytes())
        save(self.out/"report.json",report)
        with self.assertRaisesRegex(WorkflowError,"受测快照"):
            delivery_summary(self.out,report)
        with self.assertRaisesRegex(WorkflowError,"受测快照"):
            apply_job(self.config,self.out)

    def test_apply_verifies_source_review_receipt_and_supports_older_deliveries(self):
        self.run_product()
        audit = self.out / "review-context.json"
        audit.write_bytes(audit.read_bytes() + b" ")
        with self.assertRaisesRegex(WorkflowError, "公开交付材料已改变"):
            apply_job(self.config, self.out)
        report = read(self.out / "report.json")
        del report["artifact_sha256"]["review-context.json"]
        save(self.out / "report.json", report)
        audit.unlink()
        self.assertEqual(apply_job(self.config, self.out)["status"], "applied")

    def test_refused_review_retries_once_with_public_role_specific_feedback(self):
        calls={role:[] for role in ROLES}
        reviews=[]
        reason="请简化发货倒计时实现中的重复判断。"
        brief=["核对输入零时显示的标签。"]
        def adjust(role,docs,result):
            calls[role].append(deepcopy(docs))
            if role=="developer":
                result["files"][0]["content"]+=f"# Candidate implementation {len(calls[role])}\n"
            elif role=="reviewer":
                if not reviews:
                    result.update(approved=False,reason=reason,test_brief=brief)
                reviews.append(deepcopy(result))
            return result

        import job_usage
        meter = job_usage.JobMeter(job_usage.initial(),lambda: None)
        self.run_product(adjust,meter=meter)
        counts = job_usage.summary({"state":"finished","_meter":meter.raw})["total"]
        self.assertEqual((counts["calls"],counts["rework_calls"],counts["missing_usage_calls"]),(7,3,7))
        self.assertIsNone(counts["total_tokens"])
        self.assertEqual([len(calls[r]) for r in ROLES],[1,2,2,2])
        contract=read(self.out/"contract.json")
        self.assertEqual(contract["acceptance"][0]["evidence"], [{"ref":"chat","quote":"0 显示今天","document":"主窗口"}])
        for role in ("developer","tester","reviewer"):
            self.assertTrue(all(payload["contract"]==contract for payload in calls[role]))
        self.assertEqual(calls["developer"][1]["public_review_feedback"],reason)
        first_tester,second_tester=calls["tester"]
        self.assertEqual(second_tester,{**first_tester,"observable_test_requests":brief})
        for payload in calls["tester"]:
            for key in ("diff","sources","public_review_feedback","test_evidence"):
                self.assertNotIn(key,payload)
            self.assertNotIn(reason,str(payload))
            self.assertNotIn("Candidate implementation",str(payload))
        history=self.out/"attempts"/"01"
        self.assertEqual(read(history/"review.json"),reviews[0])
        self.assertEqual(read(self.out/"review.json"),reviews[1])
        self.assertEqual(read(history/"decision.json")["status"],"needs_changes")
        self.assertNotEqual(reviews[0]["change_id"],reviews[1]["change_id"])
        self.assertEqual((history/"change.patch").read_text(),calls["reviewer"][0]["diff"])
        self.assertEqual((self.out/"change.patch").read_text(),calls["reviewer"][1]["diff"])
        self.assertEqual(read(history/"evidence.json"),calls["reviewer"][0]["test_evidence"])
        self.assertEqual(read(self.out/"report.json")["prior_attempt"]["review"],"attempts/01/review.json")

    def test_delivery_summary_uses_verified_contract_terms_and_actual_checks(self):
        from server import delivery_summary
        def bind(role,docs,result):
            if role=="coordinator":
                symbol=next(s for s in docs["project"]["public_symbols"] if s["symbol"].endswith("shipping_label"))
                result["bindings"]=[dict(term="发货倒计时",target_id=symbol["id"],reason="发货标签入口",refs=["chat"])]
            return result
        test=self.run_product(bind)
        report=read(self.out/"report.json")
        summary=delivery_summary(self.out,report)
        contract=read(self.out/"contract.json")
        self.assertEqual(summary["summary"],contract["summary"])
        self.assertEqual(summary["acceptance"],contract["acceptance"])
        self.assertEqual(summary["terms"][0]["documents"],["主窗口"])
        self.assertEqual(summary["terms"][0]["target"]["path"],"src/dispatch/labels.py")
        self.assertEqual(summary["review"],read(self.out/"review.json"))
        self.assertEqual(summary["material_files"],sorted(report["artifact_sha256"]))
        counts=summary["actual_tests"]
        self.assertEqual((counts["baseline"]["status"],counts["candidate"]["executed"]),("tests_failed",1))
        self.assertEqual(counts["cases"],[dict(source=test,method="test_today",acceptance_ids=["A"],
                                              candidate="passed",failed_before=True)])
        self.assertTrue(summary["diff"]["complete"])
        self.assertIn(test,summary["diff"]["text"])
        self.assertEqual(summary["review_sources"]["binding"]["change_id"],report["change_id"])
        self.assertEqual(summary["review_sources"]["requests"],[])
        for name in ("contract.json","sources.json","project.json","public-symbols.json","evidence.json","review.json","review-context.json","change.patch"):
            with self.subTest(tampered=name):
                path=self.out/name
                original=path.read_bytes()
                try:
                    path.write_bytes(original+b" ")
                    with self.assertRaisesRegex(ValueError,"验收后有变化"):
                        delivery_summary(self.out,report)
                finally:
                    path.write_bytes(original)


if __name__=="__main__":unittest.main()
