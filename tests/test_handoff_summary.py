"""The first screen of status is backed by evidence from the same delivery."""
import tempfile
import unittest
from pathlib import Path

from chat_session import control
from common import canonical, save, sha
from server import _live_status, delivery_summary, handoff_fields


class HandoffSummaryTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.job = Path(tmp.name).resolve() / "job"
        self.out = self.job / "artifacts"
        self.out.mkdir(parents=True)
        self.commit = "a" * 40
        self.report = {"status":"passed", "candidate_commit":self.commit, "change_id":"change"}
        patch = b"a patch"
        (self.out / "change.patch").write_bytes(patch)
        self.report["patch_sha256"] = sha(patch)
        self.evidence = {
            "candidate_commit":self.commit, "change_id":"change", "patch_sha256":sha(patch), "tests":[],
            "baseline":{"status":"tests_failed"},
            "targeted":{"status":"passed", "executed":3, "failures":0, "errors":0, "skipped":0, "tested_commit":self.commit},
            "candidate":{"status":"passed", "executed":8, "failures":0, "errors":0, "skipped":1, "tested_commit":self.commit},
        }
        self.review = {"approved":True, "standards_met":True, "commit":self.commit, "change_id":"change"}
        save(self.out/"contract.json", {"summary":"Example", "bindings":[], "acceptance":[]})
        save(self.out/"sources.json", [])
        save(self.out/"project.json", {})

    def publish(self):
        self.report["evidence_id"] = sha(canonical(self.evidence))
        self.review["evidence_id"] = self.report["evidence_id"]
        save(self.out/"review.json", self.review)
        save(self.out/"evidence.json", self.evidence)
        self.report["artifact_sha256"] = {p.name:sha(p.read_bytes()) for p in self.out.iterdir()}
        save(self.job/"status.json", {"state":"finished", "result":self.report})

    def test_summary_precedes_detail_and_reports_each_tested_commit(self):
        self.publish()
        config = {"workspace": str(self.job.parent/"project")}
        response = _live_status(self.job, config, {"config":config})
        self.assertLess(list(response).index("verification"), list(response).index("result"))
        summary = response["verification"]
        self.assertEqual(summary["review"], {"approved":True, "commit":self.commit})
        self.assertEqual(response["candidate_commit"], self.commit)
        for phase in ("candidate","targeted"):
            self.assertEqual(summary["tests"][phase], self.evidence[phase])
        self.assertEqual(response["writeback"], "not_applied")
        self.assertIn("验收对象：Git 提交", response["handoff"]["reply"])
        self.assertIn("候选提交："+self.commit,response["handoff"]["reply"])
        self.assertIn("终审提交："+self.commit,response["handoff"]["reply"])

    def test_refuses_stale_review_or_targeted_tests_even_with_current_file_digests(self):
        for receipt in (self.evidence["targeted"], self.review):
            with self.subTest(receipt=receipt):
                field = "tested_commit" if receipt is self.evidence["targeted"] else "commit"
                receipt[field] = "b" * 40
                self.publish()
                with self.assertRaises(ValueError):
                    delivery_summary(self.out,self.report)
                receipt[field] = self.commit

    def test_public_review_preserves_maintenance_cost_and_keeps_legacy_receipts_readable(self):
        self.publish()
        self.assertNotIn("maintenance_cost", delivery_summary(self.out, self.report)["review"])
        config = {"workspace": str(self.job.parent/"project")}
        response = _live_status(self.job, config, {"config":config})
        self.assertIn("维护成本：未采集", response["handoff"]["reply"])
        cost = {"status": "有遗漏", "explanation": "The extra maintenance step is missing.",
                "code_evidence": ["Caller uses the new entry point."],
                "observed": ["The existing caller's test passed."],
                "inferred": ["A future caller may select the old entry point."]}
        self.review["maintenance_cost"] = cost
        self.publish()
        response = _live_status(self.job, config, {"config":config})
        self.assertEqual(response["delivery"]["review"]["maintenance_cost"], cost)
        self.assertIn("维护成本：有遗漏", response["handoff"]["reply"])
        self.assertTrue(response["verification"]["review"]["approved"])

    def test_patch_delivery_never_uses_baseline_as_the_candidate(self):
        del self.report["candidate_commit"], self.evidence["candidate_commit"], self.review["commit"]
        self.evidence["base_commit"] = self.commit
        del self.evidence["targeted"], self.evidence["candidate"]["tested_commit"]
        self.publish()
        config = {"workspace": str(self.job.parent/"project")}
        response = _live_status(self.job, config, {"config":config})
        self.assertIsNone(response["candidate_commit"])
        self.assertIsNone(response["verification"]["review"]["commit"])
        self.assertIsNone(response["verification"]["tests"]["candidate"]["tested_commit"])


    def gradle_patch(self, candidate):
        change_id = "7"*64
        self.report = {"status":"passed","profile":"android","change_id":change_id,
                       "patch_sha256":self.report["patch_sha256"]}
        self.review = {"approved":True,"standards_met":True,"change_id":change_id}
        self.evidence = {"base_commit":self.commit,"change_id":change_id,
                         "checks":{"tasks":[{"task":":sample:test","candidate":"passed","passed":True}]},
                         "tasks":[{"task":":sample:test",
                                   "baseline":{"status":"tests_failed","executed":13,"failures":1,"skipped":0},
                                   "rejected":{"status":"tests_failed","executed":13,"failures":1,"skipped":0},
                                   "candidate":candidate}]}
        self.publish()
        config = {"workspace":str(self.job.parent/"project")}
        response = _live_status(self.job,config,{"config":config})
        return response,change_id

    def test_chat_patch_summary_separates_developer_and_verified_gradle_counts(self):
        response,change_id=self.gradle_patch({"status":"passed","executed":13,"failures":0,"skipped":0})
        evidence_id=self.report["evidence_id"]
        response["android_review_repair"]={"attempts":1,"first":{"reason":"First review finding."},
              "current":{"change_id":change_id,"evidence_id":evidence_id,"development":"I did not run Gradle."}}
        host="a85b4f58-19ca-4c13-a67e-c7ca08bdc31a"
        state=self.job.parent
        save(state/"chats"/(host+".json"),{"enabled":True,"run_id":"example","changed_at":None})
        (state/"chats"/(host+".lock")).touch()
        chat=control("chat_status",state,host,lambda run:response)
        reply=chat["reply"]
        self.assertIn("终审通过，待确认写回",reply)
        self.assertIn("验收对象：补丁快照",reply)
        self.assertIn("候选标识："+change_id,reply)
        self.assertIn("测试证据号："+evidence_id,reply)
        self.assertIn("测试岗实测（Gradle/JUnit）：执行 13 项，全部通过",reply)
        self.assertIn("开发者自述：I did not run Gradle.",reply)
        self.assertNotIn("候选提交",reply)
        self.assertNotIn("终审提交",reply)
        self.assertEqual(reply.count(change_id),1)
        self.assertEqual(reply.count(evidence_id),1)
        self.assertEqual(response["verification"]["tests"]["candidate"]["executed"],13)

    def test_legacy_gradle_receipt_without_counts_stays_unknown(self):
        response,_=self.gradle_patch({"status":"passed"})
        reply=response["handoff"]["reply"]
        self.assertIn("验收对象：补丁快照",reply)
        self.assertIn("测试岗实测（Gradle/JUnit）：执行项数未知",reply)
        self.assertNotIn("全部通过",reply)

    def test_writeback_receipt_must_match_candidate_patch(self):
        digest = self.report["patch_sha256"]
        save(self.out/"applying.json", {"patch_sha256":digest})
        def state():
            return handoff_fields(self.out,self.report)["writeback"]
        self.assertEqual(state(), "started_without_completion")
        save(self.out/"applied.json", {"patch_sha256":digest})
        self.assertEqual(state(), "applied")
        self.report["evidence_id"] = "a"*64
        save(self.out/"applied.json", {"patch_sha256":digest,"candidate_commit":self.commit,"evidence_id":"b"*64})
        self.assertEqual(state(), "unverified_receipt")
        save(self.out/"applied.json", {"patch_sha256":digest,"candidate_commit":self.commit,
                                      "evidence_id":self.report["evidence_id"]})
        self.assertEqual(state(), "applied")
        save(self.out/"applied.json", {"patch_sha256":"other"})
        self.assertEqual(state(), "unverified_receipt")
        (self.out/"applied.json").write_text("truncated")
        self.assertEqual(state(), "unverified_receipt")
        (self.out/"applied.json").unlink()
        (self.out/"applied.json").symlink_to(self.out/"applying.json")
        self.assertEqual(state(), "unverified_receipt")
