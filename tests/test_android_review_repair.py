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
        (self.state/"project").mkdir()
        config = {"workspace":str(self.state/"project"),"input_root":str(self.state/"project"),
                  "roles":{}, "coordinator_strategy":"classic-v1"}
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
                  "workspace_id":"sample", "workspace_type":"android",
                  "base_commit":self.base,**identity}
        for name in android_review_repair.FILES:
            if name.endswith(".json"):
                save(first/name,{})
        (first/"android/change.patch").write_bytes(patch_bytes)
        save(first/"contract.json",{"summary":"Original request","bindings":[], "acceptance":[]})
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

    def run_repair(self, expected_attempt, *, approved=False, interrupt=False):
        """Use the worker and persisted job, substituting only Git and the Android build."""
        def build(repo, base, rooms, contract, standards, out, config, *, repair, **kwargs):
            if interrupt:
                (out/"partial.log").write_text("interrupted")
                raise RuntimeError("worker interrupted")
            patch_bytes = f"repair {expected_attempt}".encode()
            change_id = sha(canonical({"base_commit":base,"patch_sha256":sha(patch_bytes)}))
            task = {"task":":feature:testDebugUnitTest"}
            for phase in ("baseline","rejected","candidate"):
                xml = f"<testsuite name='{phase}'/>".encode()
                path = out/"android"/phase/"junit-1.xml"
                path.parent.mkdir(parents=True)
                path.write_bytes(xml)
                task[phase] = {"artifact_dir":phase,"xml_sha256":{path.name:sha(xml)},
                               "status":"passed", "executed":3, "failures":0, "skipped":0}
            evidence = {"base_commit":base, "change_id":change_id, "tasks":[task],
                        "checks":{"passed":True,"tasks":[]},
                        "review_rework":{key:repair["review"][key] for key in ("change_id","evidence_id","reason")}}
            identity = {"change_id":change_id,"evidence_id":sha(canonical(evidence))}
            save(out/"android/gradle-evidence.json",evidence)
            save(out/"android/discovery.json",repair["plan"])
            save(out/"android/report.json",identity)
            (out/"android/change.patch").write_bytes(patch_bytes)
            save(out/"review-context.json",{"binding":identity,"requests":[],"deliveries":[]})
            save(out/"review.json",{"approved":approved,"standards_met":approved,"reason":"Second finding",**identity})
            if not approved:
                return {"status":"needs_changes", "failure_kind":"review_changes_requested", **identity}
            save(out/"evidence.json",evidence)
            (out/"change.patch").write_bytes(patch_bytes)
            return {"status":"passed", "evidence_passed":True, "review_passed":True,
                    "patch_sha256":sha(patch_bytes), **identity}

        def launch(job, active, initial):
            server.work(job.name)
        with patch.object(server,"_launch_worker",side_effect=launch), \
             patch.object(android_review_repair,"base_of",return_value=self.base), \
             patch("android_bridge.run_android_job",side_effect=build) as runner:
            status = server.resume_android_review(RUN,expected_attempt=expected_attempt)
        runner.assert_called_once()
        return status, runner.call_args.kwargs["repair"]

    def test_three_attempts_use_latest_rejection_and_keep_both_earlier_directories(self):
        second, original = self.run_repair(1)
        self.assertEqual(original["patch"], b"first candidate patch")
        self.assertEqual(second["result"]["status"], "needs_changes")
        first_repair = self.job/"android-review-repair"/"artifacts"
        self.assertEqual(second["artifacts_dir"], str(first_repair))
        before = {f:sha(f.read_bytes()) for d in (self.first, first_repair) for f in d.rglob("*") if f.is_file()}
        with patch.object(server,"_launch_worker") as launch:
            self.assertEqual(server.resume_android_review(RUN)["result"],second["result"])
            launch.assert_not_called()
        third, rejected = self.run_repair(2,approved=True)
        self.assertEqual(rejected["patch"], b"repair 1")
        self.assertEqual(rejected["review"]["reason"], "Second finding")
        self.assertEqual(rejected["review"]["evidence_id"],second["result"]["evidence_id"])
        self.assertEqual(third["artifacts_dir"],str(self.job/"android-review-repair"/"attempt-3"/"artifacts"))
        self.assertEqual(third["result"]["status"],"passed")
        self.assertEqual(third["result"]["source_attempt"],2)
        self.assertEqual(third["android_review_repair"]["first"]["change_id"],original["review"]["change_id"])
        self.assertEqual(third["delivery"]["review"]["change_id"],third["result"]["change_id"])
        self.assertEqual(third["delivery"]["diff"]["text"],"repair 2")
        self.assertEqual(before,{f:sha(f.read_bytes()) for f in before})
        with patch.object(server,"_launch_worker") as launch:
            for number in (1,2,3):
                self.assertEqual(server.resume_android_review(RUN,expected_attempt=number)["result"], third["result"])
            launch.assert_not_called()

    def test_preview_and_confirmation_bind_third_snapshot_never_the_first_two(self):
        previous, _ = self.run_repair(1)
        current, _ = self.run_repair(2, approved=True)
        with patch("apply_change.apply_job", return_value={"status":"preview"}) as write:
            preview = server.preview_change(RUN)
            self.assertEqual(write.call_args.args[1], Path(current["artifacts_dir"]))
            write.reset_mock()
            for kwargs in ({}, {"candidate_id":previous["result"]["change_id"], "evidence_id":preview["evidence_id"]},
                           {"candidate_id":preview["candidate_id"], "evidence_id":previous["result"]["evidence_id"]}):
                with self.assertRaisesRegex(ValueError, "批准"):
                    server.apply_change(RUN, True, **kwargs)
            write.assert_not_called()
            server.apply_change(RUN, True, candidate_id=preview["candidate_id"], evidence_id=preview["evidence_id"])
            self.assertEqual(write.call_args.args[1], Path(current["artifacts_dir"]))

    def test_interrupted_repair_retries_from_frozen_source_in_fresh_directory(self):
        failed, first = self.run_repair(1,interrupt=True)
        self.assertEqual(failed["state"],"failed")
        retried, source = self.run_repair(2,approved=True)
        self.assertEqual(source,first)
        self.assertEqual(retried["result"]["source_attempt"],1)
        self.assertEqual(retried["result"]["status"],"passed")
        self.assertEqual((Path(failed["artifacts_dir"])/"partial.log").read_text(),"interrupted")
        self.assertNotEqual(retried["artifacts_dir"],failed["artifacts_dir"])

    def test_tampered_reproduction_cannot_start_another_worker(self):
        second, _ = self.run_repair(1)
        (Path(second["artifacts_dir"])/"android/rejected/junit-1.xml").write_bytes(b"<changed/>")
        with patch.object(server,"_launch_worker") as launch:
            with self.assertRaisesRegex(ValueError,"JUnit"):
                server.resume_android_review(RUN,expected_attempt=2)
            launch.assert_not_called()

    def test_repair_cannot_replace_original_contract_between_rounds(self):
        second, _ = self.run_repair(1)
        save(Path(second["artifacts_dir"])/"contract.json",{"summary":"Changed scope"})
        with patch.object(server,"_launch_worker") as launch:
            with self.assertRaisesRegex(ValueError,"验收条件"):
                server.resume_android_review(RUN,expected_attempt=2)
            launch.assert_not_called()

    def test_v014_checkpoint_has_no_attempt_fields(self):
        self.run_repair(1)
        status = server.read_json(self.job/"status.json")
        for key in ("source_attempt","attempt","history"):
            status["_review_repair"].pop(key)
        save(self.job/"status.json",status)
        self.assertEqual(server.status(RUN)["artifacts_dir"],str(self.job/"android-review-repair/artifacts"))
        third, source = self.run_repair(2,approved=True)
        self.assertEqual(source["patch"],b"repair 1")
        self.assertEqual(third["result"]["source_attempt"],2)

    def test_concurrent_resume_is_one_launch_and_fresh_query_detects_orphan(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        start = Barrier(2)
        descriptors = []

        def resume(_):
            start.wait(timeout=5)
            return server.resume_android_review(RUN, expected_attempt=1)

        def launch(job, active, initial):
            descriptors.append(os.dup(active.fileno()))

        try:
            with patch.object(server, "_launch_worker", side_effect=launch):
                with ThreadPoolExecutor(max_workers=2) as workers:
                    responses = list(workers.map(resume, range(2)))
            self.assertEqual(len(descriptors), 1)
            self.assertEqual([r["android_review_repair"]["attempt"] for r in responses], [2, 2])
        finally:
            for fd in descriptors:
                os.close(fd)
        current = server.status(RUN)
        self.assertEqual(current["execution"]["phase"], "failed")
        self.assertEqual(current["next_review_attempt"], 2)
        self.assertEqual(server.get_usage(RUN)["usage"]["current_round"], 2)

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
