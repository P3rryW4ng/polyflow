"""Switching one role keeps the approval, policy and isolation boundaries intact."""
from copy import deepcopy
from dataclasses import replace
import unittest
from unittest.mock import patch

from common import HERE, ROLES, STR, TESTER, WorkflowError, canonical, obj
from job_usage import JobMeter, initial
from provider_common import ModelCallError
import role_strategies
from rooms import Rooms


class RoleStrategyTests(unittest.TestCase):
    def setUp(self):
        self.project = HERE / "sample-project"
        self.roles = {r: {"backend": "codex", "model": "stub"} for r in ROLES}
        self.schema = obj({"reason": STR})

    def test_only_developer_guidance_changes_for_the_same_inputs(self):
        self.assert_guidance_change("developer", "impact-v1", ("调用方", "维护成本", "reason"))

    def test_only_tester_guidance_changes_for_the_same_inputs(self):
        self.assert_guidance_change("tester", "generalize-v1", ("共同规则",))

    def assert_guidance_change(self, selected_role, strategy, phrases):
        old = Rooms(self.project, self.roles)
        self.roles[selected_role]["strategy"] = strategy
        new = Rooms(self.project, self.roles)
        self.roles[selected_role]["strategy"] = "default-v1"
        docs = {"role_contract": "Keep the public API.", "standards": {"Q1": "one rule"},
                "contract": {"acceptance": [{"id": "B", "verification": "test"}]}}
        snapshot = deepcopy(docs)
        for role in ROLES:
            expected_schema = TESTER if role == "tester" else self.schema
            result = {"files": [], "cases": []} if role == "tester" else {"reason": "ok"}
            delivered = []
            with self.subTest(role=role), patch("providers.call_role", return_value=(result, {"model":"stub"})) as provider:
                for rooms in (old, new):
                    self.assertEqual(rooms.call(role, docs, deepcopy(expected_schema)), result)
                    backend, model, recipient, payload, schema = provider.call_args.args
                    self.assertEqual((backend, model, recipient, schema), ("codex", "stub", role, expected_schema))
                    self.assertEqual(payload["private_note"], rooms.read_note(role, role))
                    self.assertEqual(payload["private_note"]["text"], old.read_note(role, role)["text"])
                    delivered.append({k:v for k,v in payload.items() if k != "private_note"})
                    self.assertNotIn(rooms.notes[role]["marker"].encode(), canonical(rooms.calls))
                    self.assertNotIn(canonical(rooms.notes[role]["text"]), canonical(rooms.calls))
                self.assertEqual(provider.call_count, 2)
                before, after = delivered
                self.assertEqual(before, snapshot)
                self.assertEqual(old.calls[-1]["strategy"], "default-v1")
                if role == selected_role:
                    self.assertEqual(new.calls[-1]["strategy"], strategy)
                    self.assertEqual({**after, "role_contract":before["role_contract"]}, before)
                    self.assertTrue(after["role_contract"].startswith(before["role_contract"]))
                    for phrase in phrases:
                        self.assertIn(phrase, after["role_contract"])
                else:
                    self.assertEqual(after, before)
                    self.assertEqual(new.calls[-1]["strategy"], "default-v1")
        self.assertEqual(docs, snapshot)

    def test_unregistered_and_cross_role_selections_never_call_the_provider(self):
        with patch("providers.call_role") as provider:
            for role in ROLES:
                self.assertIn("default-v1", role_strategies.available(role))
                self.assertEqual("impact-v1" in role_strategies.available(role), role == "developer")
                self.assertEqual("generalize-v1" in role_strategies.available(role), role == "tester")
            for role, key in (("unknown","default-v1"), ("developer","../external.py"),
                              ("developer", None), ("tester","impact-v1"), ("coordinator","impact-v1"),
                              ("developer","generalize-v1"), ("coordinator","generalize-v1"),
                              ("reviewer","generalize-v1")):
                with self.subTest(role=role, key=key), self.assertRaises(WorkflowError):
                    Rooms(self.project, {role: {"strategy": key}})
            provider.assert_not_called()

    def test_strategy_cannot_replace_schema_or_access_a_private_note(self):
        self.roles["developer"]["strategy"] = "impact-v1"
        meter = JobMeter(initial(), lambda: None)
        rooms = Rooms(self.project, self.roles, meter=meter)
        strategy = rooms.strategies["developer"]
        for value in ({"owned_roots":["/"]}, rooms.notes["tester"]["marker"]):
            rooms.strategies["developer"] = replace(strategy, guidance=lambda field: value)
            with patch("providers.call_role") as provider, self.assertRaisesRegex(WorkflowError, "developer.*impact-v1"):
                rooms.call("developer", {}, self.schema)
            provider.assert_not_called()
            self.assertEqual(rooms.calls[-1]["failure_kind"], "strategy_error")
        self.assertEqual(meter.raw["calls"], [])
        rooms.strategies["developer"] = strategy
        with patch("providers.call_role") as provider, self.assertRaises(WorkflowError):
            rooms.call("developer", {"contract":rooms.notes["tester"]}, self.schema)
        provider.assert_not_called()
        self.assertNotIn(rooms.notes["tester"]["marker"].encode(), canonical(rooms.calls))

    def test_impact_cannot_bypass_delivery_checks_or_add_unrequested_fields(self):
        self.roles["developer"]["strategy"] = "impact-v1"
        rooms = Rooms(self.project, self.roles)
        for event, error, kind in ((ModelCallError("test error"), ModelCallError, "provider_error"),
                                   (({"reason":"extra field"}, {}), WorkflowError, "invalid_delivery"),
                                   (({"files":rooms.notes["tester"]["text"]}, {}), WorkflowError, "invalid_delivery")):
            with patch("providers.call_role", side_effect=[event]) as provider, self.assertRaises(error):
                rooms.call("developer", {}, obj({"files": STR}))
            self.assertNotIn("reason", provider.call_args.args[3]["role_contract"])
            self.assertEqual(rooms.calls[-1]["failure_kind"], kind)
            self.assertEqual(rooms.calls[-1]["strategy"], "impact-v1")
            self.assertNotIn("receipt", rooms.calls[-1])
