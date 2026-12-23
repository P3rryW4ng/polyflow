"""Synthetic approved batch and integrity checks at the cross-module handoff."""
from copy import deepcopy
import unittest
from unittest.mock import patch

import test_android_batch as example
from android_entry_pin import freeze, load
from common import WorkflowError, canonical, read, save, sha
from lifecycle import request_digest


class EntryPinTests(unittest.TestCase):
    def setUp(self):
        batch = example.BatchTests()
        self.addCleanup(batch.doCleanups)
        batch.setUp()
        batch.simulate()
        self.job, self.request, self.out = batch.job, batch.request, batch.out
        batch.pin.update(acceptance_count=7, clarification_count=1)
        batch.frozen["clarifications"] = [{"answer":"Use the original unit."}]
        discovery = dict(model=dict(projects=[dict(name=":lib"),dict(name=":page")]),
                         **{k:batch.frozen[k] for k in ("standards","contract","clarifications")})
        self.enterContext(patch("android_entry_pin.load_frozen", return_value=discovery))
        self.assertEqual(batch.run_job()["status"],"batch_passed")
        previous = read(self.job/"status.json")
        old_meter = dict(calls=[dict(role="reviewer",status="succeeded")], history=[dict(end=0)])
        old = dict(_discovery={"checkpoint_id":"3"*64}, _android_slice={"pin_id":"1"*64},
                   _previous_answers=[], _answer=batch.frozen["clarifications"][0],
                   _request_sha256=request_digest(self.request))
        save(self.out.parents[1]/"prior-status.json",dict(old, _meter=old_meter))
        previous.update(old,run_id=self.job.name)
        meter = previous["_meter"]
        meter.update(reason="android_batch", history=[dict(end=0),dict(end=1)])
        meter["calls"][:0] = old_meter["calls"]
        self.previous = previous
        self.pin = freeze(self.job,self.request,previous)
        self.saved = self.job/"android-entries"/self.pin["pin_id"]/"prior-status.json"
        save(self.saved,previous)

    def test_preserves_only_the_reviewed_files_without_relying_on_live_status(self):
        save(self.job/"status.json",dict(state="running",_android_entry=self.pin))
        before = {p:p.read_bytes() for p in self.job.rglob("*") if p.is_file()}
        docs = load(self.job,self.request,dict(self.pin,attempt=2))
        self.assertEqual(self.pin["integration_count"],1)
        self.assertEqual(self.pin["prior_change_id"],self.previous["result"]["change_id"])
        self.assertEqual(self.pin["prior_evidence_id"],self.previous["result"]["evidence_id"])
        self.assertEqual(docs["prior_plan"],read(self.out/"plan.json"))
        self.assertEqual(docs["prior_report"],self.previous["result"])
        self.assertEqual(docs["prior_focus"],"old")
        self.assertEqual(docs["model"]["projects"][1]["name"],":page")
        result = read(self.out/"round-1/regression/result.json")
        self.assertEqual(docs["prior_cases"],result["cases"])
        self.assertEqual(len(result["cases"]),3)
        for group in ("sources","tests"):
            self.assertEqual(len(docs[group]),3)
            self.assertEqual(sha(canonical(docs[group])),result[group+"_sha256"])
        self.assertFalse(any("twice(n)>2" in text for text in docs["sources"].values()))
        self.assertEqual(before,{p:p.read_bytes() for p in self.job.rglob("*") if p.is_file()})

    def test_previous_state_request_answers_and_ledger_cannot_drift(self):
        for key, value in (("state","running"),("run_id","other"),("_android_entry",self.pin),
                           ("_answer",{}),("_previous_answers",[{}]),("_android_slice",{}),("_discovery",{}),
                           ("_request_sha256","0"*64),("result",dict(status="needs_changes"))):
            with self.subTest(key=key), self.assertRaises(WorkflowError):
                freeze(self.job,self.request,dict(self.previous,**{key:value}))
        for key,index in (("calls",0),("calls",-1),("history",0),("history",-1)):
            edited = deepcopy(self.previous)
            edited["_meter"][key][index] = {}
            with self.subTest(key=key,index=index), self.assertRaises(WorkflowError):
                freeze(self.job,self.request,edited)
        save(self.job/"request.json",dict(self.request,title="Different request"))
        with self.assertRaises(WorkflowError):
            load(self.job,self.request,self.pin)

    def test_changed_evidence_rejected_even_after_replacing_live_status(self):
        save(self.job/"status.json",dict(state="finished"))
        for name in ("plan.json","calls.json","report.json","pin.json","round-1/batch.patch",
                     "round-1/T1/trial-1/inputs.json","round-1/T2/trial-1/control/result.json",
                     "round-1/regression/junit.json","round-1/review.json","round-1/binding.json",
                     "round-1/evidence.json"):
            original = (self.out/name).read_bytes()
            with self.subTest(path=name),self.assertRaises(WorkflowError):
                (self.out/name).write_bytes(b"{}")
                load(self.job,self.request,self.pin)
            (self.out/name).write_bytes(original)

    def test_changed_calls_and_cross_task_context_reuse_blocked(self):
        path = self.out/"calls.json"
        calls = read(path)
        calls[-1]["receipt"]["thread_id"] = calls[0]["receipt"]["thread_id"]
        save(path,calls)
        with self.assertRaises(WorkflowError):
            freeze(self.job,self.request,self.previous)

    def test_pin_fields_protected_and_paths_checked_before_read(self):
        for key in self.pin:
            with self.subTest(key=key), self.assertRaises(WorkflowError):
                load(self.job,self.request,dict(self.pin,**{key:"0"*64}))
        with patch("android_entry_pin._json",side_effect=AssertionError("unexpected read")):
            for key in ("../../escape","/tmp/other",False):
                with self.assertRaises(WorkflowError):
                    load(self.job,self.request,dict(self.pin,pin_id=key))
        backup = self.saved.rename(self.saved.with_suffix(".saved"))
        self.saved.symlink_to(backup)
        with self.assertRaises(WorkflowError):
            load(self.job,self.request,self.pin)
