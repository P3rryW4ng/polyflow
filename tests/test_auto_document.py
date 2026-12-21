"""Only the host transport, role replies and installation are fixtures here."""
import os
from pathlib import Path
import shutil
import sys
from unittest.mock import patch
import unittest

import chat_session
from common import WorkflowError, read, sha
import impact_execution
import impact_preview
import server
import test_compatibility as gap
import test_compatibility_integration as compatibility
import test_impact_preview as preview
from typescript_vitest import Vitest


class DocumentTests(unittest.TestCase):
    runner = preview.PreviewJobTests.runner
    variant = "correct"
    ask = False
    reject = 0

    def setUp(self):
        preview.PreviewJobTests.setUp(self)
        self.document = self.workspace/"tickets.md"
        self.document.write_text(gap.CHANGE + "\n" + gap.PRESERVE)
        self.baseline = {p:p.read_bytes() for p in self.workspace.rglob("*") if p.is_file()}

    def model(self, backend, model, role, docs, schema):
        if role == "coordinator" and "requirement_sources" in docs:
            if self.ask and not docs.get("clarifications"):
                self.calls.append(role)
                return dict(summary="确认渠道", acceptance=[], bindings=[], terms=[],
                            questions=["包括窗口吗？"]), {}
            if "proposed_contract" in docs:
                self.calls.append(role)
                return dict(decisions=[dict(source_ref="answer-1", reason="包括窗口", status="behavior",
                    acceptance_ids=["A"], superseded_by="", replacement_quote="")]), {}
        if role == "developer" and "public_review_feedback" in docs:
            self.calls.append(role)
            self.assertEqual(docs["public_review_feedback"], "避免嵌套的条件表达式")
            body = docs["sources"][gap.CORE]
            old = next(row for row in body.splitlines() if "if (cancelled)" in row)
            better = """  if (cancelled && status === 'expired' && channel === 'web') return '线上复核';
  if (cancelled && status === 'expired' && channel === 'desk') return '窗口复核';
  if (cancelled) return status === 'expired' ? '申请复核' : '原路退款';"""
            return dict(files=[dict(path=gap.CORE,content=body.replace(old,better))],reason="简化分支"), {}
        response, receipt = compatibility.DiscoverBeforeCopy.model(self,backend,model,role,docs,schema)
        if role == "coordinator" and "requirement_sources" in docs:
            sources = docs["requirement_sources"]
            self.assertEqual(sources[0]["name"], "tickets.md")
            for item in response["acceptance"]:
                cite, = item["evidence"]
                cite["ref"] = next(s["id"] for s in sources[0]["segments"] if cite["quote"] in s["text"])
            if self.ask:
                response["acceptance"][0]["evidence"].append(dict(ref="answer-1", quote="包括窗口。"))
        if "preserve_ids" in schema["properties"]:
            response["preserve_ids"] = []
        if role == "reviewer":
            self.assertNotIn("public_review_feedback",docs)
            if self.calls.count(role) <= self.reject:
                response.update(approved=False,standards_met=False,reason="避免嵌套的条件表达式")
        return response,receipt

    def start(self, mode=server.AUTO_DOCUMENT):
        return chat_session.dispatch_job(self.state,self.identity,None,dict(files=[str(self.document)],
            workflow=mode,request_id="one"),server.start_job)

    def test_known_ambiguity_blocks_before_planning_and_continues_original_job(self):
        self.ask = True
        first = self.start()
        self.assertEqual(first["handoff"]["phase"], "needs_clarification",first.get("result"))
        self.assertEqual(self.calls,["coordinator"])
        self.assertTrue(first["automatic"])
        self.assertFalse(self.inspect.called)
        self.inspect.side_effect = WorkflowError("无法确认调用链")
        question = first["result"]["question_id"]
        resumed = server.answer_job(first["run_id"],question,"包括窗口。")
        self.assertEqual(resumed["run_id"],first["run_id"])
        self.assertEqual(resumed["handoff"]["phase"],"impact_unresolved",resumed.get("result"))
        self.assertIn("无法确认调用链",resumed["handoff"]["reply"])
        self.assertNotIn("developer",self.calls)
        self.assertNotIn("impact_confirmation",resumed)
        self.assertEqual(server.answer_job(first["run_id"],question,"包括窗口。")["run_id"],first["run_id"])
        self.assertEqual(self.launch.call_count,2)

    def test_read_only_request_cannot_be_upgraded_by_retry_or_public_json(self):
        result = self.start("impact-preview")
        self.assertEqual(result["handoff"]["phase"],"impact_preview")
        with self.assertRaisesRegex(ValueError,"request_id"):
            self.start()
        with self.assertRaisesRegex(ValueError,"workflow"):
            self.start("auto")
        with self.assertRaises(ValueError):
            server.start_job(title="text",workflow=server.AUTO_DOCUMENT)
        self.launch.assert_called_once()
        self.assertNotIn("automatic",result)

    def test_automatic_coverage_requires_every_acceptance_and_two_independent_readings(self):
        data = {"changes":[{"acceptance":"A"}]}
        contract = {"acceptance":[{"id":"A"},{"id":"B"}]}
        keep, missing = {"preserve_ids":["B"]}, {"preserve_ids":[]}
        for left,right in ((missing,missing),(keep,missing),(missing,keep)):
            with self.assertRaises(WorkflowError):
                impact_preview._coverage(contract,data,left,right)
        impact_preview._coverage(contract,data,keep,keep)
        self.assertEqual(data["preserve_ids"],["B"])

    def test_stale_plan_cannot_authorize_auto_development(self):
        verify = impact_execution.verify_confirmation
        def stale(*args):
            (self.workspace/gap.CORE).write_text("manual changes")
            verify(*args)
        with patch.object(impact_execution,"verify_confirmation",side_effect=stale), \
                patch.object(impact_execution,"run_confirmed") as execute:
            result = self.start()
        self.assertEqual(result["handoff"]["phase"],"blocked",result.get("result"))
        self.assertNotIn("impact_confirmation",result)
        self.assertNotIn("can_confirm_preview",result["handoff"])
        self.assertEqual((self.workspace/gap.CORE).read_text(),"manual changes")
        execute.assert_not_called()
        self.assertEqual(self.calls,["coordinator"])

    def automatic(self):
        if not (sys.platform=="darwin" and os.getenv("POLYFLOW_TYPESCRIPT_PATH")
                and shutil.which("node") and shutil.which("npm")):
            self.skipTest("requires local macOS Vitest")
        deps = Path(os.environ["POLYFLOW_TYPESCRIPT_PATH"]).resolve().parent
        self.inspect.side_effect = preview.PreviewJobTests.original_inspect
        def offline(folder, files, plan):
            return Vitest(Path(shutil.which("node")).resolve(), Path(shutil.which("npm")).resolve(),
                          deps, plan, ["offline-test-fixture"], sha(files["package-lock.json"][0]))
        with patch.object(impact_execution,"prepare",side_effect=offline):
            result = self.start()
        self.assertEqual(self.start()["run_id"], result["run_id"])
        self.launch.assert_called_once()
        self.assertEqual(self.baseline,{p:p.read_bytes() for p in self.workspace.rglob("*") if p.is_file()})
        self.assertFalse((self.state/"writebacks").exists())
        self.assertEqual(result["impact_confirmation"]["source"],"automatic")
        self.assertNotIn("confirmed_at",result["impact_confirmation"])
        with self.assertRaises(ValueError):
            server.confirm_preview(result["run_id"],result["impact_confirmation"]["preview_id"])
        return result

    def test_legacy_regression_is_repaired_in_one_worker_without_user_confirmation(self):
        self.variant = "broken"
        result = self.automatic()
        self.assertEqual(result["handoff"]["phase"],"confirmed_preview_passed",result["result"])
        plan = result["impact_confirmation"]
        self.assertTrue(plan["compatibility"]["repaired"])
        self.assertEqual((plan["assertions"],plan["combinations"]),(19,48))
        self.assertEqual({x["expected"] for x in plan["work_items"]},{"线上复核","窗口复核"})
        self.assertTrue(all(x["source"]!="chat" and x["owner"]==gap.CORE for x in plan["work_items"]))
        self.assertEqual(self.calls,["coordinator","coordinator","tester","tester","developer","developer","reviewer"])
        self.assertIn("请验收",result["handoff"]["reply"])
        self.assertNotIn("已确认预览",result["handoff"]["reply"])

    def test_review_retry_freezes_the_tests_and_approves_only_the_repaired_snapshot(self):
        self.reject = 1
        result = self.automatic()
        self.assertEqual(result["handoff"]["phase"],"confirmed_preview_passed",result["result"])
        self.assertIn("首审退回",result["handoff"]["reply"])
        current = Path(result["artifacts_dir"])
        first = current.parent/"review-01"
        self.assertFalse(read(first/"review.json")["approved"])
        self.assertTrue(read(current/"review.json")["approved"])
        self.assertNotEqual(read(first/"review.json")["change_id"],result["result"]["change_id"])
        self.assertEqual(read(current/"review.json")["change_id"],result["result"]["change_id"])
        self.assertEqual(read(first/"review.json")["evidence_id"],result["impact_confirmation"]["prior_evidence_id"])
        self.assertEqual((first/"tester.patch").read_bytes(),(current/"tester.patch").read_bytes())
        self.assertEqual(self.calls[-4:],["developer","reviewer","developer","reviewer"])
        for name in ("review.json", "tester.patch", "candidate/vitest.json", "review-context.json"):
            with self.subTest(name=name):
                path = first/name
                body = path.read_bytes()
                path.write_bytes(b"{}")
                self.assertNotIn("delivery",server.status(result["run_id"]))
                path.write_bytes(body)
        self.assertIn("delivery",server.status(result["run_id"]))

    def test_second_rejection_never_becomes_a_delivery_or_loops(self):
        self.reject = 2
        result = self.automatic()
        self.assertEqual(result["handoff"]["phase"],"needs_changes",result["result"])
        self.assertNotIn("delivery",result)
        self.assertNotIn("请验收",result["handoff"]["reply"])
        self.assertEqual(self.calls.count("reviewer"),2)
        self.assertEqual(self.calls.count("developer"),2)
