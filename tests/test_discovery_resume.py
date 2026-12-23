"""Check the ordinary Android discovery handoff in a private, synthetic console."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import fcntl
import json
import os
from pathlib import Path
import tempfile
from threading import Barrier
import unittest
from unittest.mock import patch

import job_usage
import lifecycle
import server


RUN = "185175dc-e609-44d7-bd68-41082c60c68a"
OTHER = "22f04f07-ee25-4ef9-b614-c9071c62c558"
KEY = "a" * 64
BASE = "b" * 40


def snapshot(root):
    return {path.relative_to(root): path.read_bytes() for path in root.rglob("*") if path.is_file()}


class DiscoveryResumeTests(unittest.TestCase):
    def setUp(self):
        state = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, POLYFLOW_STATE=str(state)))
        (state/"project").mkdir()
        config = {"workspace": str(state/"project"), "input_root": str(state/"project"), "roles": {}}
        server.save_json(state/"config.json", config)
        self.request = {"title": "Synthetic example", "files": [], "workflow": "feature", "config": config}
        answers = [{"answer": "keep the first rule"}, {"answer": "clarify the exception"}]
        report = {"profile": "android", "workspace_type": "git", "workflow": "feature",
                  "base_commit": BASE, "failed_stage": "discovery", "status": "blocked",
                  "android_report": "android/report.json", "clarifications": answers}
        self.prior = {"run_id": RUN, "state": "finished", "result": report,
                      "_previous_answers": answers[:-1], "_answer": answers[-1],
                      "_request_sha256": lifecycle.request_digest(self.request), "_meter": job_usage.initial()}
        job_usage.JobMeter(self.prior["_meter"], lambda: None).finish()
        self.job = server.job_dir(RUN)
        self.other = server.job_dir(OTHER)
        for job in (self.job, self.other):
            (job/"artifacts").mkdir(parents=True)
            (job/"active.lock").touch()
            server.save_json(job/"request.json", self.request)
        server.save_json(self.job/"status.json", self.prior)
        server.save_json(self.job/"artifacts"/"report.json", report)
        server.save_json(self.other/"status.json", {"run_id": OTHER, "state": "running"})
        self.lock_worker(self.other)
        self.other_before = snapshot(self.other)
        self.identity = {"checkpoint_id": KEY, "base_commit": BASE, "acceptance_count": 26,
                         "clarification_count": 2, "hashes": {"contract.json": "c"*64}}
        self.freeze = self.enterContext(patch("android_discovery_checkpoint.freeze",
                                              side_effect=lambda *_: deepcopy(self.identity)))
        self.git = self.enterContext(patch("common.git"))
        self.git.return_value.stdout = (BASE + "\n").encode()
        self.launch = self.enterContext(patch.object(server, "_launch_worker", side_effect=self.hold_worker))

    def tearDown(self):
        self.assertEqual(snapshot(self.other), self.other_before)

    def lock_worker(self, job):
        active = self.enterContext((job/"active.lock").open("rb"))
        fcntl.flock(active, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def hold_worker(self, job, active, initial):
        # Retain the lock exactly as an inherited descriptor would in the actual worker.
        self.worker = os.dup(active.fileno())
        self.addCleanup(self.release_worker)
        return True

    def release_worker(self):
        if self.worker is not None:
            os.close(self.worker)
            self.worker = None

    def test_preview_is_read_only_and_not_a_launch(self):
        before = snapshot(self.job)
        preview = server.resume_android_discovery(RUN)
        self.assertEqual(preview["checkpoint_id"], KEY)
        self.assertEqual(preview["base_commit"], BASE)
        self.assertEqual((preview["acceptance_count"], preview["clarification_count"]), (26, 2))
        self.assertTrue(preview["draft_only"])
        self.assertNotIn("hashes", preview)
        self.freeze.assert_called_once_with(self.job, self.request, self.prior)
        self.launch.assert_not_called()
        self.assertEqual(snapshot(self.job), before)

    def test_active_worker_lock_or_running_status_prevents_reentry(self):
        self.lock_worker(self.job)
        before = snapshot(self.job)
        for run in (RUN, OTHER):
            for args in ((), (KEY, BASE)):
                with self.subTest(run=run, confirm=bool(args)), self.assertRaises(ValueError):
                    server.resume_android_discovery(run, *args)
        self.launch.assert_not_called()
        self.freeze.assert_not_called()
        self.assertEqual(snapshot(self.job), before)

    def test_changed_checkpoint_after_preview_rejects_stale_confirmation(self):
        preview = server.resume_android_discovery(RUN)
        before = snapshot(self.job)
        self.identity["checkpoint_id"] = "d"*64
        with self.assertRaises(ValueError):
            server.resume_android_discovery(RUN, preview["checkpoint_id"], preview["base_commit"])
        self.launch.assert_not_called()
        self.assertEqual(snapshot(self.job), before)

    def test_partial_or_mismatching_confirmation_preserves_original(self):
        before = snapshot(self.job)
        for key, base in ((None, BASE), (KEY, None), ("d"*64, BASE), (KEY, "e"*40),
                          ("../bad", BASE), (KEY, "HEAD")):
            with self.subTest(key=key, base=base), self.assertRaises(ValueError):
                server.resume_android_discovery(RUN, checkpoint_id=key, base_commit=base)
        self.launch.assert_not_called()
        self.assertEqual(snapshot(self.job), before)

    def test_interrupted_preparation_is_retryable(self):
        write = server.save_json
        def interrupted(path, value):
            if path.name == "status.json":
                raise OSError("simulated interruption")
            write(path,value)
        with patch.object(server, "save_json", side_effect=interrupted), self.assertRaises(OSError):
            server.resume_android_discovery(RUN, KEY, BASE)
        self.assertEqual(server.read_json(self.job/"status.json"), self.prior)
        self.launch.assert_not_called()
        server.resume_android_discovery(RUN, KEY, BASE)
        self.launch.assert_called_once()

    def test_draft_directory_never_reused_after_partial_worker(self):
        draft = self.job/"android-discovery"/KEY/"attempt-1"/"draft.patch"
        draft.parent.mkdir(parents=True)
        draft.write_bytes(b"old")
        with self.assertRaisesRegex(ValueError,"不能覆盖"):
            server.resume_android_discovery(RUN, KEY, BASE)
        self.assertEqual(draft.read_bytes(),b"old")
        self.launch.assert_not_called()

    def test_duplicate_confirmations_use_one_worker_and_preserve_prior_decisions(self):
        preview = server.resume_android_discovery(RUN)
        start = Barrier(2)

        def confirm(_):
            start.wait(timeout=5)
            return server.resume_android_discovery(RUN, preview["checkpoint_id"], preview["base_commit"])

        with ThreadPoolExecutor(max_workers=2) as workers:
            responses = list(workers.map(confirm, range(2)))
        self.launch.assert_called_once()
        job, _, initial = self.launch.call_args.args
        self.assertEqual(job, self.job)
        self.assertEqual(initial["state"], "running")
        self.assertEqual(initial["run_id"], RUN)
        for key in ("_answer", "_previous_answers", "_request_sha256"):
            self.assertEqual(initial[key], self.prior[key])
        self.assertEqual(server.read_json(job/"android-discovery"/KEY/"prior-status.json"), self.prior)
        for response in responses:
            self.assertEqual((response["run_id"], response["state"]), (RUN, "running"))
            self.assertEqual(response["writeback"], "not_applied")
            self.assertEqual(response["android_discovery"]["attempt"], 1)
            self.assertNotIn("hashes", response["android_discovery"])
            self.assertFalse(any(k.startswith("_") for k in response))
            self.assertNotIn("clarify the exception", json.dumps(response))
        self.assertEqual(server.read_json(job/"request.json"), self.request)
        self.assertEqual(server.read_json(job/"artifacts"/"report.json"), self.prior["result"])

        # A replay after the worker finished must not dispatch another worker either.
        completed = dict(initial, state="finished", result={"profile": "android", "status": "blocked",
                                                           "failed_stage": "gradle"})
        server.save_json(job/"status.json", completed)
        self.release_worker()
        replay = server.resume_android_discovery(RUN, KEY, BASE)
        self.assertEqual((replay["state"], replay["result"]), ("finished", completed["result"]))
        self.assertFalse(any(k.startswith("_") for k in replay))
        self.launch.assert_called_once()

    def test_retry_is_bound_to_the_new_failure_and_is_itself_idempotent(self):
        server.resume_android_discovery(RUN, KEY, BASE)
        initial = self.launch.call_args.args[2]
        failed = dict(initial, state="failed", error="worker stopped")
        server.save_json(self.job/"status.json", failed)
        self.release_worker()
        with patch("android_discovery_checkpoint.load_frozen"):
            preview = server.resume_android_discovery(RUN)
            self.assertNotEqual(preview["checkpoint_id"], KEY)
            self.assertEqual(preview["attempt"], 2)
            for _ in range(2):
                current = server.resume_android_discovery(RUN, preview["checkpoint_id"], BASE)
                self.assertEqual(current["android_discovery"]["attempt"], 2)
                self.assertEqual(current["state"], "running")
        self.assertEqual(self.launch.call_count, 2)
        prior = self.job/"android-discovery"/KEY/"attempt-2"/"prior-failure.json"
        self.assertEqual(server.read_json(prior), failed)


if __name__ == "__main__":
    unittest.main()
