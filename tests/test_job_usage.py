"""Accounting invariants for failed, in-flight, and validated role calls."""
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from common import HERE, ROLES, WorkflowError
from job_usage import JobMeter, active_roles, continue_meter, initial, problem, summary
from provider_common import ModelCallError
from rooms import Rooms


class JobUsageTests(unittest.TestCase):
    def setUp(self):
        self.record = {"state":"running","_meter":initial()}
        self.meter = JobMeter(self.record["_meter"],lambda: None)
        roles = {role:{"backend":"codex","model":"test"} for role in ROLES}
        self.rooms = Rooms(HERE/"sample-project",roles,meter=self.meter)
        self.schema = {"required":["ok"]}
        self.usage = {"input_tokens":9,"output_tokens":3,"cached_input_tokens":5,
                      "reasoning_output_tokens":2,"total_tokens":12}

    def test_failed_lookup_partial_interruption_and_output_validation(self):
        events = [({"ok":True},{"usage":self.usage}),ModelCallError("no counters"),
                  ModelCallError("partial",usage={**self.usage,"complete":False}),
                  ({"unexpected":True},{"usage":self.usage})]
        with patch("providers.call_role",side_effect=events):
            self.rooms.call("coordinator",{},self.schema)
            for expected in (ModelCallError,ModelCallError,WorkflowError):
                with self.assertRaises(expected):
                    self.rooms.call("coordinator",{"format_feedback":"private text"},self.schema)
        self.meter.finish()
        self.record["state"] = "finished"
        result = summary(self.record,details=True)
        stats = result["total"]
        self.assertEqual((stats["calls"],stats["failed_calls"],stats["rework_calls"]),(4,3,3))
        self.assertEqual((stats["known_tokens"],stats["missing_usage_calls"],stats["total_tokens"]),(36,2,None))
        self.assertEqual((stats["rework_known_tokens"],stats["rework_tokens"]),(24,None))
        self.assertEqual(stats["issues"],{"contract_retry":3,"provider_error":2,"invalid_delivery":1})
        self.assertNotIn("private text",json.dumps(result))
        self.assertEqual(result["roles"]["tester"]["total_tokens"],0)

    def test_live_and_interrupted_timers_and_legacy_absence(self):
        with patch("job_usage.monotonic_ns",side_effect=[1_000_000,3_000_000,9_000_000]):
            raw = initial()
            meter = JobMeter(raw,lambda: None)
            meter.begin("tester",None)
            live = summary({"state":"running","_meter":raw})
        self.assertEqual((live["elapsed_ms"],live["roles"]["tester"]["elapsed_ms"]),(8,6))
        self.assertEqual((live["total"]["pending_calls"],live["total"]["total_tokens"]),(1,None))
        crash = summary({"state":"failed","_meter":raw})
        self.assertIsNone(crash["elapsed_ms"])
        self.assertIsNone(crash["roles"]["tester"]["elapsed_ms"])
        self.assertEqual(crash["roles"]["tester"]["issues"],{"interrupted":1})
        self.assertEqual(summary({"state":"finished"}),{"availability":"unavailable","elapsed_ms":None})

    def test_public_failure_codes_exclude_free_text(self):
        record = {"state":"finished","result":{"status":"needs_changes","failed_stage":"checks",
                  "evidence_passed":False,"reason":"private diagnostic"}}
        self.assertEqual(problem(record),{"kind":"test_gate_failed","stage":"checks"})
        record["result"].update(status="novel status",failed_stage="private stage",failure_kind="private issue")
        self.assertEqual(problem(record),{"kind":"other","stage":None})

    def test_rounds_account_for_wait_and_technical_retry_exactly_once(self):
        def clock(second):
            return patch.multiple("job_usage", monotonic_ns=lambda: second * 1_000_000_000,
                                  utc_now=lambda: f"2026-12-15T00:00:{second:02d}+00:00")

        with clock(0):
            record = {"state": "running", "_meter": initial()}
            meter = JobMeter(record["_meter"], lambda: None)
            first = meter.begin("coordinator", None)
        with clock(3):
            meter.end(first, self.usage, "succeeded")
            meter.finish()
            record.update(state="finished", result={"status": "needs_clarification"})
        before = json.dumps(record)
        with clock(7):
            self.assertEqual(summary(record)["current_wait_ms"], 4000)
        with clock(10):
            self.assertEqual(summary(record)["current_wait_ms"], 7000)
            resumed = continue_meter(record, "clarification")
            self.assertEqual(json.dumps(record), before)
            meter = JobMeter(resumed, lambda: None)
            second = meter.begin("coordinator", None)
        with clock(12):
            meter.end(second, self.usage, "provider_error")
            meter.finish()
            failed = {"state": "failed", "_meter": resumed}
        with clock(15):
            recovered = continue_meter(failed, "technical_retry")
            meter = JobMeter(recovered, lambda: None)
            third = meter.begin("reviewer", "review_rework")
        with clock(16):
            meter.end(third, self.usage, "succeeded")
            meter.finish()
        result = summary({"state": "finished", "_meter": recovered}, details=True)
        self.assertEqual((result["active_ms"], result["user_wait_ms"], result["current_wait_ms"],
                          result["wall_ms"]), (6000, 7000, 0, 16000))
        self.assertEqual([r["round"] for r in result["operations"]], [1, 2, 3])
        self.assertEqual([r["total"]["total_tokens"] for r in result["rounds"]], [12, 12, 12])
        self.assertEqual(result["roles"]["coordinator"]["total_tokens"], 24)
        total = result["total"]
        self.assertEqual((total["total_tokens"], total["technical_retry_tokens"],
                          total["rework_tokens"]), (36, 12, 0))

    def test_concurrent_operations_and_automatic_rework(self):
        with patch("job_usage.monotonic_ns", return_value=0):
            raw = initial()
            meter = JobMeter(raw, lambda: None)
            first = meter.begin("tester", None, scope="A")
            second = meter.begin("tester", None, scope="B")
            with self.assertRaises(ValueError):
                meter.next_round("review_rework")
        with patch("job_usage.monotonic_ns", return_value=4_000_000):
            meter.end(first, self.usage, "succeeded")
            meter.end(second, self.usage, "succeeded")
            meter.next_round("review_rework")
            redo = meter.begin("tester", "review_rework", scope="A")
        with patch("job_usage.monotonic_ns", return_value=7_000_000):
            meter.end(redo, self.usage, "succeeded")
            meter.finish()
        result = summary({"state": "finished", "_meter": raw}, details=True)
        self.assertEqual(result["active_ms"], 7)
        self.assertEqual(result["roles"]["tester"]["elapsed_ms"], 11)
        self.assertEqual(result["operations"][2]["attempt"], 2)
        self.assertEqual(result["rounds"][1]["roles"]["tester"]["rework_tokens"], 12)
        self.assertEqual(result["user_wait_ms"], 0)

    def test_interruption_and_missing_legacy_history_are_not_zero_usage(self):
        self.meter.begin("tester", None)
        with self.assertRaises(ValueError):
            continue_meter(self.record, "technical_retry")
        self.record.update(state="failed")
        resumed = {"state": "running", "_meter": continue_meter(self.record, "technical_retry")}
        self.assertEqual(active_roles(resumed), [])
        measured = summary(resumed, details=True)
        self.assertEqual(measured["operations"][0]["status"], "interrupted")
        self.assertIsNone(measured["active_ms"])
        self.assertIsNone(measured["total"]["total_tokens"])
        raw = continue_meter({"state": "finished"}, "workflow_retry")
        meter = JobMeter(raw, lambda: None)
        meter.end(meter.begin("developer", None), self.usage, "succeeded")
        meter.finish()
        partial = summary({"state": "finished", "_meter": raw})
        self.assertEqual((partial["availability"], partial["total"]["known_tokens"]), ("partial", 12))
        for key in ("active_ms", "wall_ms", "user_wait_ms"):
            self.assertIsNone(partial[key])
        self.assertIsNone(partial["total"]["total_tokens"])
        self.assertIsNone(partial["rounds"][0]["total"]["total_tokens"])
        self.assertEqual(partial["rounds"][1]["total"]["total_tokens"], 12)

    def test_legacy_elapsed_including_pause_cannot_be_split_after_the_fact(self):
        for marker in ({"_answer": {"question_id": "q"}}, {"_android_attempt": 2}):
            record = {"state": "finished", "_meter": {"calls": [], "elapsed_ms": 5000}, **marker}
            measured = summary(record)
            self.assertEqual(measured["elapsed_ms"], 5000)
            self.assertIsNone(measured["active_ms"])
            self.assertIsNone(measured["user_wait_ms"])
            raw = continue_meter(record, "workflow_retry")
            raw["elapsed_ms"] = 10
            resumed = summary({"state": "finished", "_meter": raw})
            self.assertIsNone(resumed["active_ms"])
            self.assertEqual(resumed["known_active_ms"], 10)

    def test_completed_provider_response_with_invalid_shape_keeps_full_usage(self):
        failure = ModelCallError("internal diagnostic",usage=self.usage)
        failure.kind = "invalid_delivery"
        with patch("providers.call_role",side_effect=failure), self.assertRaises(ModelCallError):
            self.rooms.call("reviewer",{},self.schema)
        row = summary(self.record)["roles"]["reviewer"]
        self.assertEqual((row["total_tokens"],row["failed_calls"],row["missing_usage_calls"]),(12,1,0))
        self.assertEqual(row["issues"],{"invalid_delivery":1})

    def test_existing_terminal_trace_distinguishes_provider_success_from_rejection(self):
        stages = []
        with patch("providers.call_role",return_value=({"ok":True},{"usage":self.usage})):
            for index, (name,status) in enumerate([("extract","accepted"),("check_conflicts","invalid"),
                                                    ("check_conflicts","invalid")]):
                self.rooms.call("coordinator",{"format_feedback":"retry"} if index == 2 else {},self.schema)
                stages.append({"name":name,"status":status,"model_call_index":index})
        self.record.update(state="finished",result={"coordinator_run":{"stages":stages},"status":"blocked",
                           "failed_stage":"coordinator","reason":"规格引用了不存在的原文片段。"})
        original = json.dumps(self.record)
        measured = summary(self.record,details=True)
        validate = [row["contract_validation"] for row in measured["operations"]]
        self.assertEqual([v["status"] for v in validate],["accepted","invalid","invalid"])
        self.assertNotIn("issue",validate[1])
        self.assertEqual(validate[2]["issue"],"invalid_source_ref")
        stats = measured["roles"]["coordinator"]
        self.assertEqual((stats["failed_calls"],stats["call_errors"],stats["validation_rejections"]),(2,0,2))
        self.assertEqual((stats["rework_calls"],stats["total_tokens"]),(1,36))
        self.assertEqual(problem(self.record,measured["operations"]),{"kind":"invalid_source_ref","stage":"coordinator"})
        self.assertEqual(json.dumps(self.record),original)


if __name__ == "__main__":
    unittest.main()
