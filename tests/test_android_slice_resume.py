"""Drive the Android slice CLI and status gate in temporary, synthetic consoles."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from io import StringIO
import fcntl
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


BASE = "b" * 40
KEY = "a" * 64
FOCUS = "AC4"


def snapshot(folder):
    return {p.relative_to(folder): p.read_bytes() for p in folder.rglob("*") if p.is_file()}


class SliceResumeTests(unittest.TestCase):
    def setUp(self):
        self.state = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ,POLYFLOW_STATE=str(self.state)))
        self.run_id = str(uuid4())
        self.job = server.job_dir(self.run_id)
        self.other = server.job_dir(str(uuid4()))
        workspace = self.state/"sample"
        workspace.mkdir()
        config = {"workspace":str(workspace), "input_root":str(workspace), "roles":{}}
        server.save_json(self.state/"config.json",config)
        self.request = {"config":config,"title":"local rule","files":[]}
        discovery = dict(base_commit=BASE,attempt=1,acceptance_count=4,clarification_count=2,
                         checkpoint_id="c"*64,started_at="prior",head_at_start=BASE)
        self.original = dict(state="finished",run_id=self.run_id,
                             _request_sha256=lifecycle.request_digest(self.request),
                             _meter=job_usage.initial(),_discovery=discovery,
                             _answer={"answer":"private reply"},_previous_answers=[{"answer":"one"}],
                             result=dict(status="development_draft",module=":sample",reason="prior"))
        job_usage.JobMeter(self.original["_meter"],lambda:None).finish()
        for job in (self.job,self.other):
            job.mkdir(parents=True)
            (job/"active.lock").touch()
            server.save_json(job/"request.json",self.request)
        server.save_json(self.job/"status.json",self.original)
        server.save_json(self.other/"status.json",dict(state="running",run_id=self.other.name))
        other = self.enterContext((self.other/"active.lock").open("rb"))
        fcntl.flock(other,fcntl.LOCK_EX|fcntl.LOCK_NB)
        self.unrelated = snapshot(self.other)
        self.pin = dict(pin_id=KEY, base_commit=BASE, module=":sample", acceptance_ids=["AC1"],
                        acceptance_count=4,clarification_count=2,draft_sha256="e"*64,hashes={"secret":1})
        self.freeze = self.enterContext(patch("android_draft_pin.freeze_draft", side_effect=lambda *a, focus_id:
            dict(self.pin, focus_id=focus_id, pin_id=KEY if focus_id==FOCUS else "d"*64)))
        self.load = self.enterContext(patch("android_draft_pin.load_draft"))
        self.launch = self.enterContext(patch.object(server,"_launch_worker",side_effect=self.hold))
        self.executor = Mock()
        self.executor.verify.return_value = True
        self.executor.resume.return_value = dict(status="slice_passed",base_commit=BASE,module=":sample",
            scope="local function only",change_id="e"*64,evidence_id="f"*64,review_passed=True,
            tests=dict(executed=3,passed=3,failed=0,skipped=0))
        self.enterContext(patch.dict(sys.modules,android_slice=self.executor))

    def tearDown(self):
        self.assertEqual(snapshot(self.other),self.unrelated)

    def hold(self,job,active,initial):
        self.worker = os.dup(active.fileno())
        self.addCleanup(self.release)
        return True

    def release(self):
        if self.worker is not None:
            os.close(self.worker)
            self.worker = None

    def confirm(self):
        return server.resume_android_slice(self.run_id,KEY,BASE,FOCUS)

    def test_cli_readonly_preview_and_confirm(self):
        def command(*args):
            out = StringIO()
            with redirect_stdout(out), patch.object(sys,"argv",[
                "manage.py","--state",str(self.state),"resume-android-slice",self.run_id,"--focus-id",FOCUS,*args]):
                manage.main()
            return json.loads(out.getvalue())

        before = snapshot(self.job)
        preview = command()
        self.assertEqual(snapshot(self.job),before)
        self.assertEqual(preview["focus_id"],FOCUS)
        self.assertNotIn("hashes",preview)
        self.launch.assert_not_called()
        response = command("--pin-id",preview["pin_id"],"--base-commit",preview["base_commit"])
        self.assertEqual(response["android_slice"]["focus_id"],FOCUS)
        self.assertFalse(response["android_slice"]["writeback_allowed"])
        self.assertEqual(response["state"],"running")
        self.assertFalse(any(k.startswith("_") for k in response))
        self.assertNotIn("private reply",json.dumps(response))
        self.launch.assert_called_once()

    def test_reject_partial_stale_and_wrong_focus(self):
        before = snapshot(self.job)
        for args in [(KEY,None,FOCUS),(None,BASE,FOCUS),(KEY,BASE,None),(KEY,BASE,"AC2"),("x",BASE,FOCUS),(KEY,"HEAD",FOCUS)]:
            with self.assertRaises(ValueError):
                server.resume_android_slice(self.run_id,*args)
        self.pin["base_commit"]="d"*40
        with self.assertRaises(ValueError):
            self.confirm()
        self.assertEqual(snapshot(self.job),before)
        self.launch.assert_not_called()

    def test_no_running_or_non_draft_job_can_be_launched(self):
        with self.assertRaises(ValueError):
            server.resume_android_slice(self.other.name)
        with (self.job/"active.lock").open("rb") as active:
            fcntl.flock(active,fcntl.LOCK_EX|fcntl.LOCK_NB)
            with self.assertRaises(ValueError):
                self.confirm()
        for status in ["blocked","passed","needs_changes"]:
            server.save_json(self.job/"status.json",dict(self.original,result={"status":status}))
            with self.assertRaises(ValueError):
                self.confirm()
        self.freeze.assert_not_called()
        self.launch.assert_not_called()

    def test_concurrent_confirmation_and_replay_launch_once(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(lambda _:self.confirm(), range(2)))
        self.assertTrue(all(r["state"]=="running" for r in responses))
        path = self.job/"android-slices"/KEY
        self.assertEqual(server.read_json(path/"prior-status.json"),self.original)
        server.work(self.run_id)
        self.release()
        status = self.confirm()
        self.launch.assert_called_once()
        self.executor.resume.assert_called_once()
        self.assertEqual(status["handoff"]["phase"],"slice_passed")
        self.assertIn("执行 3 项", status["handoff"]["reply"])
        self.assertIn("整单未验收", status["handoff"]["reply"])
        self.assertEqual(status["writeback"],"not_applied")
        self.assertEqual(status["progress"]["events"][-1]["kind"],"ended")
        raw = server.read_json(self.job/"status.json")
        for key in ("_discovery","_answer","_previous_answers","_request_sha256"):
            self.assertEqual(raw[key],self.original[key])
        self.assertNotIn("delivery",status)
        self.executor.verify.assert_called_with(path/"artifacts",raw["result"])
        self.assertEqual(server.get_usage(self.run_id)["outcome"],"slice_passed")
        for fn in [lambda:server.preview_change(self.run_id),lambda:server.apply_change(self.run_id,True),
                   lambda:server.resume_android_discovery(self.run_id),
                   lambda:server.resume_android_slice(self.run_id,focus_id=FOCUS)]:
            with self.assertRaises(ValueError):
                fn()

    def test_stale_or_missing_evidence_invalidates_status_and_replay(self):
        self.confirm()
        server.work(self.run_id)
        self.release()
        before = snapshot(self.job)
        self.executor.verify.return_value = False
        self.assertEqual(server.get_usage(self.run_id)["outcome"],"needs_revalidation")
        for result in (self.confirm(),server.status(self.run_id)):
            self.assertEqual(result["handoff"]["phase"],"needs_revalidation")
            self.assertNotIn("通过",result["handoff"]["reply"])
            self.assertNotIn("review_passed",result["result"])
            self.assertEqual(result["progress"]["events"][-1]["kind"],"blocked")
        self.executor.verify.side_effect = FileNotFoundError("missing")
        self.assertEqual(self.confirm()["result"]["status"],"needs_revalidation")
        self.assertEqual(snapshot(self.job),before)
        self.launch.assert_called_once()

    def test_stale_evidence_can_only_restart_after_explicit_new_confirmation(self):
        self.confirm()
        server.work(self.run_id)
        self.release()
        self.executor.verify.return_value = False
        first = snapshot(self.job)
        preview = server.resume_android_slice(self.run_id,focus_id=FOCUS)
        self.assertNotEqual(preview["pin_id"],KEY)
        self.assertEqual(self.confirm()["result"]["status"],"needs_revalidation")
        self.assertEqual(snapshot(self.job),first)
        self.launch.assert_called_once()
        self.executor.verify.return_value = True
        with self.assertRaises(ValueError):
            server.resume_android_slice(self.run_id,preview["pin_id"],BASE,FOCUS)
        self.executor.verify.return_value = False
        status = server.resume_android_slice(self.run_id,preview["pin_id"],BASE,FOCUS)
        self.assertEqual(status["android_slice"]["attempt"],2)
        self.assertEqual(self.launch.call_count,2)
        self.assertTrue((self.job/"android-slices"/KEY/"attempt-2"/"prior-failure.json").is_file())

    def test_retry_preserves_failed_attempt_requires_fresh_pin_and_focus(self):
        self.confirm()
        self.executor.resume.side_effect=OSError("failed")
        server.work(self.run_id)
        self.release()
        failed = server.read_json(self.job/"status.json")
        self.assertEqual(self.confirm()["state"],"failed")
        self.launch.assert_called_once()
        with self.assertRaises(ValueError):
            server.resume_android_slice(self.run_id,focus_id="AC2")
        preview = server.resume_android_slice(self.run_id,focus_id=FOCUS)
        self.assertNotEqual(preview["pin_id"],KEY)
        for _ in range(2):
            resp=server.resume_android_slice(self.run_id,preview["pin_id"],BASE,FOCUS)
            self.assertEqual(resp["android_slice"]["attempt"],2)
        self.assertEqual(self.launch.call_count,2)
        folder = self.job/"android-slices"/KEY
        self.assertEqual(server.read_json(folder/"prior-status.json"),self.original)
        self.assertEqual(server.read_json(folder/"attempt-2"/"prior-failure.json"),failed)
        self.assertEqual(Path(resp["artifacts_dir"]),folder/"attempt-2"/"artifacts")

    def test_interrupted_preparation_does_not_overwrite_artifacts(self):
        path = self.job/"android-slices"/KEY/"artifacts"
        path.mkdir(parents=True)
        (path/"review.json").write_text("old verdict")
        before = snapshot(self.job)
        with self.assertRaises(ValueError):
            self.confirm()
        self.assertEqual(snapshot(self.job),before)
        self.launch.assert_not_called()
