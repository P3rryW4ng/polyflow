"""Exercise batch dispatch, worker ownership and public status without a real project."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
import fcntl
from io import StringIO
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

import job_usage
import lifecycle
import manage
import server


BASE = "a"*40
KEY = "b"*64


def snapshot(job):
    return {path.relative_to(job):path.read_bytes() for path in job.rglob("*") if path.is_file()}


class BatchResumeTests(unittest.TestCase):
    def setUp(self):
        self.state = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ,POLYFLOW_STATE=str(self.state)))
        workspace = self.state/"sample"
        workspace.mkdir()
        config = dict(workspace=str(workspace), input_root=str(workspace), roles={})
        server.save_json(self.state/"config.json",config)
        self.run_id = str(uuid4())
        self.job = server.job_dir(self.run_id)
        self.other = server.job_dir(str(uuid4()))
        self.request = dict(config=config,title="synthetic request",files=[])
        discovery = dict(base_commit=BASE,attempt=1,acceptance_count=5,clarification_count=1,
                         checkpoint_id="c"*64,started_at="earlier",head_at_start=BASE)
        part = dict(pin_id="d"*64,attempt=1,focus_id="F1",module=":sample",base_commit=BASE)
        self.previous = dict(state="finished", run_id=self.run_id, _android_slice=part, _discovery=discovery,
                             _request_sha256=lifecycle.request_digest(self.request), _meter=job_usage.initial(),
                             _answer={"answer":"private answer"}, _previous_answers=[],
                             result=dict(status="slice_passed",change_id="e"*64,evidence_id="f"*64))
        job_usage.JobMeter(self.previous["_meter"],lambda:None).finish()
        for job in self.job,self.other:
            job.mkdir(parents=True)
            (job/"active.lock").touch()
            server.save_json(job/"request.json",self.request)
        server.save_json(self.job/"status.json",self.previous)
        server.save_json(self.other/"status.json",dict(state="running",run_id=self.other.name))
        other = self.enterContext((self.other/"active.lock").open("rb"))
        fcntl.flock(other,fcntl.LOCK_EX|fcntl.LOCK_NB)
        self.other_snapshot = snapshot(self.other)
        self.root = self.job/"android-batches"/KEY
        self.batch = Mock()
        self.batch.freeze.return_value = dict(pin_id=KEY,base_commit=BASE,module=":sample",
            prior_change_id="e"*64,prior_evidence_id="f"*64,acceptance_count=5,clarification_count=1,
            hashes={"private":True})
        categories = ("covered", "offline", "protocol", "integration", "decision")
        self.batch.resume.return_value = dict(status="batch_passed", module=":sample", iteration=1,
            change_id="1"*64,evidence_id="2"*64,reason="Only the isolated functions",
            tasks=[dict(id="T1",goal="local function",acceptance_ids=["F2"])],
            coverage=[dict(id=f"F{i}",category=cat,reason=cat) for i,cat in enumerate(categories,1)],
            tests=dict(executed=11,passed=11,failed=0,skipped=0))
        self.batch.verify.return_value = True
        self.enterContext(patch.dict(sys.modules,android_batch=self.batch))
        self.launch = self.enterContext(patch.object(server,"_launch_worker",side_effect=self.hold))
        self.worker = None
        self.addCleanup(self.release)

    def tearDown(self):
        self.assertEqual(snapshot(self.other),self.other_snapshot)

    def hold(self,job,active,initial):
        self.worker = os.dup(active.fileno())
        return True

    def release(self):
        if self.worker is not None:
            os.close(self.worker)
            self.worker = None

    def confirm(self,key=KEY):
        return server.resume_android_batch(self.run_id,key,BASE)

    def finish(self):
        server.work(self.run_id)
        self.release()

    def test_cli_preview_and_confirm(self):
        def cli(*args):
            stdout = StringIO()
            with redirect_stdout(stdout), patch.object(sys,"argv",[
                    "manage.py","--state",str(self.state),"resume-android-batch",self.run_id,*args]):
                manage.main()
            return json.loads(stdout.getvalue())
        before = snapshot(self.job)
        preview = cli()
        self.assertNotIn("hashes",preview)
        self.assertEqual(preview["prior_evidence_id"],"f"*64)
        self.assertEqual(snapshot(self.job),before)
        self.launch.assert_not_called()
        active = cli("--pin-id",preview["pin_id"],"--base-commit",preview["base_commit"])
        self.assertEqual(active["state"],"running")
        self.assertFalse(active["android_batch"]["writeback_allowed"])
        self.assertNotIn("android_slice",active)
        self.assertNotIn("hashes",active["android_batch"])
        self.assertNotIn("private answer",json.dumps(active))
        self.assertFalse(any(k.startswith("_") for k in active))
        self.assertEqual(active["artifacts_dir"],str(self.root/"attempt-1"/"artifacts"))
        self.launch.assert_called_once()

    def test_concurrent_replay_and_partial_approval(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual([r["state"] for r in pool.map(lambda _:self.confirm(),range(2))],
                             ["running","running"])
        self.assertEqual(server.read_json(self.root/"prior-status.json"),self.previous)
        self.finish()
        self.batch.resume.assert_called_once()
        record = server.read_json(self.job/"status.json")
        for field in ("_discovery","_android_slice","_answer","_previous_answers","_request_sha256"):
            self.assertEqual(record[field],self.previous[field])
        public = self.confirm()
        self.assertEqual(public["handoff"]["phase"],"batch_passed")
        self.assertEqual(public["execution"]["phase"],"batch_passed")
        self.assertEqual(public["progress"]["events"][-1]["kind"],"ended")
        self.assertNotIn("delivery",public)
        self.assertEqual(public["writeback"],"not_applied")
        for text in ("统一回归","整单未验收","执行 11 项","后端协议 · F3","待集成验证 · F4",
                     "待业务裁决 · F5","T1","本批离线规则 · F2","既有范围或持续约束 · F1","1"*64,"2"*64):
            self.assertIn(text,public["handoff"]["reply"])
        self.batch.verify.assert_called_with(self.root/"attempt-1"/"artifacts",record["result"])
        self.assertEqual(server.get_usage(self.run_id)["outcome"],"batch_passed")
        self.assertIsNone(server.get_usage(self.run_id)["problem"])
        self.assertEqual(public["usage"]["rounds"][-1]["reason"],"android_batch")
        for fn in (lambda:server.preview_change(self.run_id),lambda:server.apply_change(self.run_id,True),
                   lambda:server.resume_android_batch(self.run_id),lambda:server.resume_android_discovery(self.run_id),
                   lambda:server.resume_android_slice(self.run_id,"d"*64,BASE,"F1")):
            with self.assertRaises(ValueError):
                fn()
        self.launch.assert_called_once()

    def test_lock_binding_and_original_approval_required(self):
        with self.assertRaises(ValueError):
            server.resume_android_batch(self.other.name)
        with (self.job/"active.lock").open("rb") as held:
            fcntl.flock(held,fcntl.LOCK_EX|fcntl.LOCK_NB)
            with self.assertRaises(ValueError):
                self.confirm()
        for field,new in (("run_id",self.other.name), ("_android_slice",None), ("_discovery",None),
                          ("state","running"), ("result",{"status":"development_draft"}),
                          ("result",{"status":"needs_changes"}), ("_request_sha256","d"*64)):
            server.save_json(self.job/"status.json",dict(self.previous,**{field:new}))
            with self.assertRaises(ValueError):
                self.confirm()
        self.batch.freeze.assert_not_called()
        self.launch.assert_not_called()

    def test_preview_drift_and_changed_input_rejected_before_launch(self):
        before = snapshot(self.job)
        for key,base in ((KEY,None),(None,BASE),("stale",BASE),(KEY,"HEAD")):
            with self.assertRaises(ValueError):
                server.resume_android_batch(self.run_id,key,base)
        self.batch.freeze.side_effect = ValueError("original approval drifted")
        with self.assertRaisesRegex(ValueError,"approval drifted"):
            self.confirm()
        self.assertEqual(snapshot(self.job),before)
        self.launch.assert_not_called()

    def test_invalidated_verdict_requires_new_confirmation(self):
        self.confirm()
        self.finish()
        before = snapshot(self.job)
        self.batch.verify.return_value = False
        self.assertEqual(server.get_usage(self.run_id)["outcome"],"needs_revalidation")
        for status in (self.confirm(),server.status(self.run_id)):
            self.assertEqual(status["handoff"]["phase"],"needs_revalidation")
            self.assertEqual(status["progress"]["events"][-1]["kind"],"blocked")
            self.assertNotIn("通过",status["handoff"]["reply"])
            self.assertNotIn("change_id",status["result"])
        self.batch.verify.side_effect = FileNotFoundError()
        preview = server.resume_android_batch(self.run_id)
        self.assertNotEqual(preview["pin_id"],KEY)
        self.assertEqual(snapshot(self.job),before)
        self.launch.assert_called_once()
        self.batch.verify.side_effect = None
        self.batch.verify.return_value = True
        with self.assertRaises(ValueError):
            self.confirm(preview["pin_id"])
        self.batch.verify.return_value = False
        self.assertEqual(self.confirm(preview["pin_id"])["android_batch"]["attempt"],2)
        self.assertEqual(self.launch.call_count,2)

    def test_retry_preserves_inputs_and_renews_token(self):
        self.confirm()
        self.batch.resume.side_effect = OSError("failure")
        self.finish()
        failure = server.read_json(self.job/"status.json")
        self.assertEqual(self.confirm()["state"],"failed")
        preview = server.resume_android_batch(self.run_id)
        self.batch.freeze.assert_called_with(self.job,self.request,self.previous)
        self.assertNotEqual(preview["pin_id"],KEY)
        self.batch.freeze.return_value["prior_evidence_id"]="0"*64
        with self.assertRaises(ValueError):
            self.confirm(preview["pin_id"])
        self.batch.freeze.return_value["prior_evidence_id"]="f"*64
        for key in ("_android_slice","_discovery","_answer","_previous_answers","_request_sha256"):
            server.save_json(self.job/"status.json",dict(failure,**{key:None}))
            with self.assertRaises(ValueError):
                server.resume_android_batch(self.run_id)
        server.save_json(self.job/"status.json",failure)
        for _ in range(2):
            self.assertEqual(self.confirm(preview["pin_id"])["android_batch"]["attempt"],2)
        self.assertEqual(server.read_json(self.root/"prior-status.json"),self.previous)
        self.assertEqual(server.read_json(self.root/"attempt-2"/"prior-failure.json"),failure)
        self.assertEqual(self.launch.call_count,2)

    def test_attempt_paths_and_interrupted_preparation(self):
        for key,attempt in (("../x",1),("x"*64,1),(KEY,True),(KEY,0)):
            with self.assertRaises(ValueError):
                lifecycle.artifacts(self.job,{"_android_batch":dict(pin_id=key,attempt=attempt)})
        folder = self.root/"attempt-1"/"artifacts"
        folder.mkdir(parents=True)
        (folder/"review.json").write_text("old review")
        before = snapshot(self.job)
        with self.assertRaises(ValueError):
            self.confirm()
        self.assertEqual(snapshot(self.job),before)
        self.launch.assert_not_called()
