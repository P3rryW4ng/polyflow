import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import android_review_repair
from chat_session import repair_bound_android_job
from common import canonical, save, sha
import server


RUN = "dc7ca212-545a-405c-aab5-ff00e262d663"
CHAT = "b01db264-3533-42c7-8dda-ba9055d3abee"
OTHER = "e4f88f16-a61d-44bc-8feb-5a0ba04d93ed"


class AndroidReviewRepairTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name).resolve()
        setup = patch.dict(os.environ,{"POLYFLOW_STATE":str(self.state)})
        setup.start()
        self.addCleanup(setup.stop)
        self.job = self.state/"jobs"/RUN
        first = self.job/"artifacts"
        self.first = first
        first.mkdir(parents=True)
        (self.job/"active.lock").touch()
        config = {"workspace":str(self.state/"project"),"input_root":str(self.state/"project")}
        request = {"config":config,"title":"Original request","files":[]}
        save(self.state/"config.json",config)
        save(self.job/"request.json",request)
        patch_bytes = b"first candidate patch"
        self.base = "1"*40
        identity = {"change_id":sha(canonical({"base_commit":self.base,"patch_sha256":sha(patch_bytes)}))}
        xml=b"<testsuite/>"
        case = {"artifact_dir":"gradle/01/candidate","xml_sha256":{"junit-1.xml":sha(xml)}}
        evidence = {"base_commit":self.base,"change_id":identity["change_id"],
                    "checks":{"passed":True},"tasks":[{"task":":feature:testDebugUnitTest","candidate":case}]}
        identity["evidence_id"]=sha(canonical(evidence))
        report = {"profile":"android","status":"needs_changes","failure_kind":"review_changes_requested",
                  "base_commit":self.base,**identity}
        for name in android_review_repair.FILES:
            if name.endswith(".json"):
                save(first/name,{})
        (first/"android/change.patch").write_bytes(patch_bytes)
        path=first/"android/gradle/01/candidate/junit-1.xml"
        path.parent.mkdir(parents=True)
        path.write_bytes(xml)
        self.xml = path
        save(first/"android/gradle-evidence.json",evidence)
        save(first/"report.json",report)
        save(first/"review.json",{"approved":False,"reason":"The matching rule affects other inputs.",**identity})
        save(first/"review-context.json",{"binding":identity})
        save(self.job/"status.json",{"state":"finished","run_id":RUN,"result":report})
        save(self.state/"chats"/(CHAT+".json"),{"enabled":True,"run_id":RUN,"changed_at":None})
        (self.state/"chats"/(CHAT+".lock")).touch()

    def test_duplicate_chat_request_launches_only_one_worker_and_preserves_original(self):
        calls=[]
        def launch(job,active,initial):
            descriptor=os.dup(active.fileno())
            self.addCleanup(os.close,descriptor)
            calls.append(job)
        before={f:sha(f.read_bytes()) for f in self.first.rglob("*") if f.is_file()}
        with patch.object(server,"_launch_worker",side_effect=launch):
            a=repair_bound_android_job(self.state,CHAT,server.resume_android_review)
            b=repair_bound_android_job(self.state,CHAT,server.resume_android_review)
            with self.assertRaisesRegex(ValueError,"没有绑定工单"):
                repair_bound_android_job(self.state,OTHER,server.resume_android_review)
        self.assertEqual(calls,[self.job])
        self.assertEqual(a["state"],"running")
        self.assertEqual(b["run_id"],RUN)
        self.assertEqual(a["android_review_repair"],b["android_review_repair"])
        self.assertEqual(a["android_review_repair"]["attempts"],1)
        self.assertEqual(before,{f:sha(f.read_bytes()) for f in before})

    def test_changed_first_junit_report_refuses_repair_before_worker(self):
        self.xml.write_bytes(b"<changed/>")
        with patch.object(server,"_launch_worker") as launch:
            with self.assertRaisesRegex(ValueError,"JUnit"):
                repair_bound_android_job(self.state,CHAT,server.resume_android_review)
            launch.assert_not_called()

    def test_changed_original_request_is_rejected_on_resume(self):
        request=server.read_json(self.job/"request.json")
        status=server.read_json(self.job/"status.json")
        frozen=android_review_repair.freeze(self.job,request,status)
        with self.assertRaisesRegex(ValueError,"原始需求"):
            android_review_repair.resume(self.job,{**request,"title":"Changed request"},frozen,None)


if __name__ == "__main__":
    unittest.main()
