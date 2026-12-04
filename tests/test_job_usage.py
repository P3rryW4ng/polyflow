"""Accounting invariants for failed, in-flight, and validated role calls."""
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from common import HERE, ROLES, WorkflowError
from job_usage import JobMeter, initial, problem, summary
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
