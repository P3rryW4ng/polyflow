"""Bind a batch to a synthetic discovery, draft and reviewed slice."""
from copy import deepcopy
import unittest
from unittest.mock import patch

import test_android_draft_pin as draft
import test_android_slice as example
from android_batch_pin import freeze, load
import android_slice
from common import WorkflowError, read, save
from lifecycle import artifacts, continue_job


class Roles(example.Roles):
    def call(self, role, docs, schema):
        answer = super().call(role, docs, schema)
        if role == "coordinator":
            answer["id"] = "B"
        elif role == "reviewer":
            answer["checks"][0]["id"] = "B"
        self.calls[-1]["receipt"] = dict(role=role)
        return answer


class BatchPinTests(unittest.TestCase):
    def setUp(self):
        base = draft.DraftPinTests()
        self.addCleanup(base.doCleanups)
        base.setUp()
        base.frozen["standards"]["machine_rules"]["max_changed_files"] = 3
        base.frozen["contract"]["acceptance"][-1]["evidence"] = example.PLAN["quotes"]
        base.set_source(contents="package demo\ndata class Item(val n: Int)\n")
        self.job, self.request = base.job, base.request
        save(self.job/"request.json", self.request)
        pin = dict(base.pin(), attempt=1)
        previous = continue_job(base.previous,"android_slice",
                                _android_slice=pin, _discovery=base.previous["_discovery"])
        out = artifacts(self.job,previous)
        save(out.parent/"prior-status.json",base.previous)
        rooms = Roles()
        with patch("android_slice.rooms_for_job",return_value=rooms), \
             patch("android_kotlin_runner.run",side_effect=example.fake_runner):
            result = android_slice.resume(self.job,self.request,pin,None)
        self.assertEqual(result["status"],"slice_passed")
        previous["_meter"]["calls"].extend(dict(role=r["role"],status="succeeded") for r in rooms.calls)
        self.previous = dict(previous,state="finished",result=result)
        self.pin = freeze(self.job,self.request,self.previous)
        self.out = out
        self.batch_root = self.job/"android-batches"/self.pin["pin_id"]
        save(self.batch_root/"prior-status.json",self.previous)

    def test_running_status_and_retries_use_only_the_reviewed_snapshot(self):
        save(self.job/"status.json",dict(state="running",_android_batch=self.pin))
        before = {p:p.read_bytes() for p in self.job.rglob("*") if p.is_file()}
        self.assertEqual(self.pin,freeze(self.job,self.request,self.previous))
        docs = load(self.job,self.request,dict(self.pin,attempt=2,started_at="later"))
        self.assertEqual(len(docs["sources"]),2)
        self.assertIn(draft.NEW,docs["sources"])
        self.assertIn(example.IMPL["source"],docs["sources"].values())
        self.assertEqual(list(docs["tests"].values()),[example.TEST["source"]])
        self.assertNotIn(example.TEST["control"],docs["sources"].values())
        self.assertEqual(docs["prior_plan"]["id"],"B")
        self.assertEqual(docs["prior_report"],self.previous["result"])
        self.assertEqual(docs["prior_cases"][0]["method_name"],"two")
        self.assertEqual(before,{p:p.read_bytes() for p in self.job.rglob("*") if p.is_file()})

    def test_reject_changed_status_request_answers_or_prior_history(self):
        for edit in (dict(state="running"),dict(run_id="other"),dict(_android_batch=self.pin),
                     dict(_answer={"answer":"Another"}),dict(_previous_answers=[{}]),
                     dict(_discovery={}),dict(_request_sha256="0"*64),dict(result=dict(status="blocked"))):
            with self.subTest(field=next(iter(edit))),self.assertRaises(WorkflowError):
                freeze(self.job,self.request,dict(self.previous,**edit))
        for idx in (0,-1):
            prior = deepcopy(self.previous)
            prior["_meter"]["calls"][idx]["role"]="other"
            with self.assertRaises(WorkflowError):
                freeze(self.job,self.request,prior)
        save(self.job/"request.json",dict(self.request,title="Changed"))
        with self.assertRaises(WorkflowError):
            load(self.job,self.request,self.pin)

    def test_reject_replaced_slice_or_stale_evidence(self):
        for name in ("plan.json","calls.json","report.json","pin.json","round-1/developer.json",
                     "round-1/tester.json","round-1/candidate/junit.json","round-1/control/result.json",
                     "round-1/review.json","round-1/slice.patch","round-1/binding.json","round-1/evidence.json"):
            with self.subTest(name=name):
                path = self.out/name
                original = path.read_bytes()
                path.write_bytes(b"{}")
                with self.assertRaises(WorkflowError):
                    load(self.job,self.request,self.pin)
                path.write_bytes(original)

    def test_batch_identity_includes_the_exact_previous_state(self):
        path = self.batch_root/"prior-status.json"
        save(path,dict(read(path),unexpected=True))
        with self.assertRaises(WorkflowError):
            load(self.job,self.request,self.pin)
        save(path,self.previous)
        for key in self.pin:
            with self.subTest(key=key),self.assertRaises(WorkflowError):
                load(self.job,self.request,dict(self.pin,**{key:"0"*64}))

    def test_path_validation_precedes_reads_and_links_are_rejected(self):
        for bad in ("../../other","/tmp/not-this-job",True):
            with patch("android_batch_pin._json",side_effect=AssertionError("unexpected read")), \
                 self.assertRaises(WorkflowError):
                load(self.job,self.request,dict(self.pin,pin_id=bad))
        path = self.batch_root/"prior-status.json"
        backup = path.rename(path.with_suffix(".saved"))
        path.symlink_to(backup)
        with self.assertRaises(WorkflowError):
            load(self.job,self.request,self.pin)
