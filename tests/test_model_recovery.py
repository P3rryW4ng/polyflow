"""One role call can recover without replaying its work unit or minting a job."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
import unittest
from unittest.mock import call, patch

import chat_session
from common import HERE, WorkflowError
import job_usage
import lifecycle
import model_recovery
from provider_common import ModelCallError
from rooms import Rooms


def busy(seconds=None, **options):
    return ModelCallError("private details", kind="server_overloaded", retry_after_seconds=seconds, **options)


def success():
    return {"ok":True}, {"usage":{"input_tokens":20, "output_tokens":5, "total_tokens":25}}


class ModelRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 1, 1, tzinfo=timezone.utc)
        self.clock = self.enterContext(patch("model_recovery.time"))
        self.clock.monotonic_ns.side_effect = lambda: int((self.now - self.start).total_seconds()*10**9)
        self.start = self.now
        self.clock.sleep.side_effect = self.advance
        self.enterContext(patch("model_recovery.utc_now", side_effect=lambda: self.now.isoformat()))
        self.raw = job_usage.initial()
        self.job = {"state":"running", "_meter":self.raw}
        self.published = []
        self.meter = job_usage.JobMeter(self.raw, lambda: self.published.append(deepcopy(self.job)))
        self.spec = {"backend":"codex", "model":"primary", "fallback_model":"backup"}
        self.roles = {"coordinator":self.spec}
        self.rooms = Rooms(HERE/"sample-project", self.roles, meter=self.meter)
        self.transport = self.enterContext(patch("providers.call_role"))

    def advance(self, seconds):
        self.now += timedelta(seconds=seconds)

    def invoke(self, room=None):
        return (room or self.rooms).call("coordinator", {"decision":["first"]}, {"required":["ok"]})

    def test_resume_exact_input_after_timeout_and_busy(self):
        inputs = []
        def dispatch(backend, model, role, docs, schema):
            inputs.append(deepcopy((docs, schema)))
            docs["decision"].append("partial response")
            schema["required"].clear()
            if len(inputs) == 1:
                raise ModelCallError("private details", kind="timeout")
            if len(inputs) == 2:
                raise busy(2, usage={"input_tokens":2,"output_tokens":1,"total_tokens":3})
            return success()
        self.transport.side_effect = dispatch
        self.assertEqual(self.invoke(), {"ok": True})
        self.assertEqual(inputs, [inputs[0]]*3)
        self.assertEqual([a["requested_model"] for a in self.rooms.calls], ["primary","primary","backup"])
        self.assertEqual(self.clock.sleep.call_args_list, [call(5),call(2)])
        timeline = [model_recovery.progress(item)[0] for item in self.published[1:]]
        self.assertEqual([(e["phase"], e["attempt"]) for e in timeline], [
            ("waiting",1), ("retrying",2), ("waiting",2), ("retrying",3), ("recovered",3)])
        self.assertIn("备用模型 backup", next(model_recovery.lines(timeline[-1:], chat_session.ROLES)))
        self.meter.record_contract({"stages":[{"name":"check_decisions","model_call_index":2,"status":"accepted"}]})
        report = job_usage.summary(self.job, details=True)
        self.assertEqual([bool(r.get("contract_validation")) for r in report["operations"]], [False,False,True])
        self.assertEqual(report["total"]["retry_wait_ms"], 7000)
        self.assertEqual(report["total"]["technical_retry_calls"], 2)
        self.assertEqual(report["total"]["known_tokens"], 28)
        self.assertIsNone(report["total"]["total_tokens"])
        self.assertEqual(report["total"]["rework_calls"], 0)
        self.assertEqual(report["user_wait_ms"], 0)
        for private in ("private details", inputs[0][0]["private_note"]["marker"], "partial response"):
            self.assertNotIn(private, json.dumps([timeline, report, self.rooms.calls]))
        self.invoke()
        self.assertEqual(self.transport.call_args.args[1], "primary")

    def test_without_explicit_fallback_stop_after_one_retry(self):
        self.spec.pop("fallback_model")
        self.transport.side_effect = [busy(), busy(), success()]
        with self.assertRaises(ModelCallError):
            self.invoke()
        self.clock.sleep.assert_called_once_with(5)
        self.assertEqual([c.args[1] for c in self.transport.call_args_list], ["primary"]*2)
        event, = model_recovery.progress(self.job)
        self.assertEqual((event["phase"],event["attempt"],event["stop"]), ("exhausted",2,"attempt_limit"))

    def test_honors_server_hint_live_countdown_is_read_only(self):
        def waiting(seconds):
            self.assertEqual(seconds, 374)
            current = deepcopy(self.job)
            self.advance(10)
            events = model_recovery.progress(self.job)
            self.assertEqual(events[0]["remaining_seconds"], 364)
            self.assertEqual(job_usage.active_roles(self.job), [])
            view = lifecycle.progress({"state":"running","active_roles":[],"model_recovery":events})
            self.assertEqual(view["phase"], "waiting_for_model")
            with self.assertRaisesRegex(ValueError, "岗位仍在执行"):
                self.meter.next_round("technical_retry")
            self.assertEqual(self.job, current)
            self.assertEqual(self.transport.call_count, 1)
            self.advance(seconds - 10)
        self.clock.sleep.side_effect = waiting
        self.transport.side_effect = [busy(374), success()]
        self.invoke()
        self.assertEqual(job_usage.summary(self.job)["total"]["retry_wait_ms"], 374000)
        self.assertEqual(self.transport.call_args.args[1], "primary")

    def test_cumulative_wait_budget_never_shortens_server_delay(self):
        self.transport.side_effect = [busy(310), busy(317), success()]
        with self.assertRaises(ModelCallError):
            self.invoke()
        self.clock.sleep.assert_called_once_with(310)
        self.assertEqual(model_recovery.progress(self.job)[0]["stop"], "wait_limit")
        self.assertEqual(self.transport.call_count, 2)

    def test_never_wait_or_switch_for_other_failures(self):
        for error in [ModelCallError("timeout server_overloaded"), ModelCallError("denied", kind="auth"),
                      ModelCallError("bad", kind="invalid_delivery"), WorkflowError("bad"),
                      ({"unexpected":True}, {})]:
            with self.subTest(error=error):
                self.transport.side_effect = [error, success()]
                with self.assertRaises((ModelCallError,WorkflowError)):
                    self.invoke()
        self.clock.sleep.assert_not_called()
        self.assertEqual(model_recovery.progress(self.job), [])
        self.assertEqual(self.transport.call_count, 5)

    def test_retrying_stops_on_auth_error(self):
        self.transport.side_effect = [busy(0), ModelCallError("auth"), success()]
        with self.assertRaises(ModelCallError):
            self.invoke()
        self.clock.sleep.assert_called_once_with(1)
        event, = model_recovery.progress(self.job)
        self.assertEqual((event["phase"], event["stop"]), ("stopped", "non_retryable"))
        self.assertEqual(self.transport.call_count, 2)

    def test_backend_scope_and_tampered_fallback(self):
        self.spec["backend"] = "claude"
        with self.assertRaises(WorkflowError):
            self.invoke()
        self.transport.assert_not_called()
        self.spec.pop("fallback_model")
        self.transport.side_effect = busy()
        with self.assertRaises(ModelCallError):
            self.invoke()
        self.transport.assert_called_once()
        self.clock.sleep.assert_not_called()

    def test_exhaustion_within_review_rework_does_not_multiply_rework(self):
        self.rooms.review_rework = True
        self.transport.side_effect = busy()
        with self.assertRaises(ModelCallError):
            self.invoke()
        self.assertEqual(self.clock.sleep.call_args_list, [call(5),call(10)])
        event, = model_recovery.progress(self.job)
        self.assertEqual((event["phase"],event["attempt"],event["fallback"]), ("exhausted",3,True))
        metrics = job_usage.summary(self.job)["total"]
        self.assertEqual((metrics["rework_calls"], metrics["technical_retry_calls"]), (1,2))
        self.assertEqual(metrics["issues"]["review_rework"], 1)

    def test_interrupted_worker_has_no_future_retry(self):
        self.clock.sleep.side_effect = KeyboardInterrupt
        self.transport.side_effect = busy()
        with self.assertRaises(KeyboardInterrupt):
            self.invoke()
        self.job["state"] = "failed"
        event, = model_recovery.progress(self.job)
        self.assertEqual(event["stop"], "interrupted")
        self.assertNotIn("retry_at", event)
        self.assertNotIn("next_model", event)
        self.transport.assert_called_once()
        next_meter = job_usage.continue_meter(self.job, "technical_retry")
        self.assertEqual(model_recovery.progress({"state":"running", "_meter":next_meter}), [])

    def test_wait_does_not_hold_shared_meter_or_mix_two_tasks(self):
        a, b = [Rooms(HERE/"sample-project", self.roles, meter=self.meter, scope=t) for t in ("A", "B")]
        def waiting(seconds):
            if seconds == 5:
                self.invoke(b)
                self.assertEqual([(e["task"], e["phase"]) for e in model_recovery.progress(self.job)],
                                 [("A","waiting"), ("B","recovered")])
            self.advance(seconds)
        self.clock.sleep.side_effect = waiting
        self.transport.side_effect = [busy(),busy(1),success(),success()]
        self.invoke(a)
        self.assertEqual([(e["task"],e["attempt"]) for e in model_recovery.progress(self.job)], [("A",2),("B",2)])
        self.assertEqual([row["attempt"] for row in self.raw["calls"]], [1,1,2,2])
        self.meter.next_round("review_rework")
        self.assertEqual(model_recovery.progress(self.job), [])
        self.assertEqual(job_usage.summary(self.job)["total"]["technical_retry_calls"], 2)
