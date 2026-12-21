"""Read-only status and same-turn notifications use the same public facts."""
from copy import deepcopy
import json
import unittest
from unittest.mock import patch
from uuid import uuid4

from common import HERE
import job_progress
import job_usage
from provider_common import ModelCallError, reconnect_notice
from rooms import Rooms
from skills.polyflow.scripts import polyflow as skill


class ProgressTests(unittest.TestCase):
    def setUp(self):
        self.raw = job_usage.initial()
        self.history = []
        self.meter = job_usage.JobMeter(self.raw, lambda: self.history.append(deepcopy(self.raw)))
        self.run = str(uuid4())

    def read(self, raw=None, state="running", phase="running", **fields):
        if raw is None:
            raw = self.raw
        record = dict(state=state, handoff={"phase":phase}, usage={"active_ms":62010}, **fields)
        return dict(chat_id="chat", run_id=self.run, job_state=state, enabled=True, active_roles=[],
                    progress=job_progress.view(raw, record))

    def test_callback_is_local_and_status_does_not_consume_notifications(self):
        spec = {"coordinator":{"backend":"codex","model":"first","fallback_model":"second"}}
        room = Rooms(HERE/"sample-project", spec, meter=self.meter)
        def reconnect(*args):
            reconnect_notice.get()()
            reconnect_notice.get()()
            return {"ok":True}, {}
        before = reconnect_notice.get()
        with patch("providers.call_role", side_effect=reconnect):
            room.call("coordinator", {"secret":"NEVER_EXPOSE_THIS"}, {"required":["ok"]})
        self.assertIs(reconnect_notice.get(), before)
        self.assertEqual(len(self.history), 3)
        pending = self.read(self.history[1])
        self.assertTrue(pending["progress"]["active"][0]["reconnecting"])
        self.assertIn("正在重连", str(pending["progress"]["lines"]))
        raw = deepcopy(self.raw)
        data = self.read()
        self.assertEqual(data, self.read())
        self.assertEqual(self.raw, raw)
        self.assertNotIn("NEVER_EXPOSE_THIS", json.dumps(data))
        self.assertEqual([e["kind"] for e in data["progress"]["events"]],
                         ["role_started","reconnecting","reconnected"])
        self.assertEqual(skill._updates(data, 2)["notifications"], data["progress"]["events"][2:])
        self.assertEqual(skill._updates(data, 3)["notifications"], [])

    def test_transport_retry_and_review_rework_remain_separate(self):
        spec = {"coordinator":{"backend":"codex","model":"main","fallback_model":"other"}}
        room = Rooms(HERE/"sample-project", spec, meter=self.meter)
        failures = [ModelCallError("PRIVATE",kind=kind) for kind in ("stream_disconnected","server_overloaded")]
        with patch("providers.call_role", side_effect=failures + [({"ok":True},{})]), patch("model_recovery.time.sleep"):
            room.call("coordinator", {}, {"required":["ok"]})
        self.assertIsNone(reconnect_notice.get())
        self.meter.next_round("review_rework", feedback={"reason":"缺测\n字符串零" + "x"*250, "private":"PRIVATE"})
        row = self.meter.begin("tester", "review_rework", model="test")
        data = self.read()["progress"]
        self.assertEqual([e["kind"] for e in data["events"]], ["role_started","waiting","retry_started","waiting",
                         "retry_started","recovered","review_returned","role_started"])
        self.assertEqual((data["retries"], data["review_rounds"]), (2, 1))
        self.assertIn("上次退回 · 缺测 字符串零", str(data["lines"]))
        self.assertEqual(len(data["events"][-2]["reason"]), 180)
        self.assertNotIn("PRIVATE", str(data))
        self.meter.end(row, None, "succeeded")
        self.meter.next_round("checks_rework")
        self.assertEqual(self.read()["progress"]["events"][-1]["kind"], "checks_returned")
        self.assertEqual(self.read()["progress"]["review_rounds"], 1)


    def test_status_counts_must_come_from_this_round(self):
        self.meter.testing()
        self.meter.testing({"candidate":{"executed":5}})
        self.assertNotIn("本轮实测", str(self.read()["progress"]["lines"]))
        row = {"executed":5,"failures":0,"errors":0,"skipped":0,"data":"PRIVATE"}
        self.meter.testing({"baseline":dict(row, failures=1), "candidate":row})
        self.assertIn("本轮实测", str(self.read()["progress"]["lines"]))
        self.assertNotIn("PRIVATE", str(self.read()))
        self.meter.next_round("review_rework", feedback={"reason":"先补测。" * 80})
        self.assertNotIn("本轮实测", str(self.read()["progress"]["lines"]))
        self.assertTrue(self.raw["events"][-1]["reason"].endswith("。"))

    def test_fast_events_and_resume_do_not_lose_first_call(self):
        self.meter.finish()
        old = dict(state="finished", result=dict(status="needs_clarification"), _meter=self.raw)
        stopped = self.read(state="finished",phase="needs_clarification",result=old["result"])
        cursor = stopped["progress"]["cursor"]
        self.assertEqual(cursor, 1)
        raw = job_usage.continue_meter(old, "clarification")
        self.assertFalse(self.raw["events"])
        running = job_usage.JobMeter(raw, lambda: None)
        running.begin("developer", None, scope="A")
        running.begin("tester", None, scope="B")
        data = self.read(raw)
        self.assertEqual([r["task"] for r in data["progress"]["active"]], ["A","B"])
        with patch.object(skill, "bound_command", return_value=data):
            result = skill.wait_for_job(None, None, [self.run], cursor)
        self.assertEqual([e["seq"] for e in result["notifications"]], [2,3])
        self.assertNotIn("progress", result)
        self.assertEqual(result["cursor"], 3)

    def test_completed_only_on_verified_handoff_and_terminal_redelivery_is_empty(self):
        passed = dict(result={"status":"passed"},delivery={"review":{"approved":True}})
        for phase, fields, kind in (
            ("awaiting_writeback_confirmation", passed, "completed"),
            ("needs_revalidation", passed, "blocked"),
            ("impact_unresolved", dict(result={"status":"impact_preview"}), "ended"),
            ("needs_changes", dict(result=dict(status="needs_changes", failed_stage="checks",
                                               review_passed=False, evidence_passed=False)), "blocked"),
            ("needs_changes", dict(result=dict(status="needs_changes", review_passed=False,
                                               evidence_passed=True, reason="补测")), "review_returned"),
            ("needs_changes", dict(result=dict(status="needs_changes",
                                               failure_kind="review_changes_requested")), "review_returned"),
        ):
            data = self.read(state="finished",phase=phase,**fields)
            self.assertEqual(skill._updates(data, 0)["notifications"][-1]["kind"], kind)
            self.assertEqual(skill._updates(data, 1)["notifications"], [])
        self.assertNotIn("completed", str(self.read(state="finished", phase="awaiting_writeback_confirmation")))

    def test_off_stops_delivery_even_if_new_events_arrived(self):
        self.meter.begin("coordinator", None)
        for state in ("running", "finished"):
            reply = self.read(state=state)
            reply.update(enabled=False, reply="old result")
            with patch.object(skill, "bound_command", return_value=reply):
                result = skill.wait_for_job(None, None, [self.run], 0)
            self.assertFalse(result["enabled"])
            self.assertEqual(result["notifications"], [])
            self.assertEqual(result["cursor"], 0)
            self.assertNotIn("progress", result)
            self.assertNotIn("old result", str(result))
            self.assertEqual(reply["progress"]["events"][0]["seq"], 1)

    def test_rebinding_unknown_cursor_and_disabled_chat_stop_wait(self):
        for cursor in (-1, 1, True):
            with patch.object(skill, "bound_command", return_value=self.read()), self.assertRaises(ValueError):
                skill.wait_for_job(None, None, [self.run], cursor)
        data = self.read()
        with patch.object(skill, "bound_command", return_value=data), self.assertRaises(ValueError):
            skill.wait_for_job(None, None, [str(uuid4())], 0)
        data["enabled"] = False
        with patch.object(skill, "bound_command", return_value=data):
            self.assertFalse(skill.wait_for_job(None, None, [self.run], 0)["enabled"])
        legacy = self.read({"calls":[]},state="finished")
        self.assertIsNone(legacy["progress"])
        with patch.object(skill, "bound_command", return_value=legacy):
            self.assertEqual(skill.wait_for_job(None, None, [self.run]), legacy)
            self.assertEqual(skill.wait_for_job(None, None, [self.run], 0)["notifications"], [])
            with self.assertRaises(ValueError):
                skill.wait_for_job(None, None, [self.run], 1)
