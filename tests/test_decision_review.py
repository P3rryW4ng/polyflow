"""Offline coordinator replies exercise the source and test binding gates."""
from copy import deepcopy
from types import SimpleNamespace
import unittest

from common import WorkflowError, canonical, sha
from coordinator_strategy import prepare_contract
from workflow import expected_cases


class DecisionReviewTests(unittest.TestCase):
    def setUp(self):
        self.answers = [
            {"source_ref": "answer-1", "answer": "收藏和消息都隐藏。"},
            {"source_ref": "answer-2", "answer": "更正前一次答复。只隐藏收藏数，消息数仍按原规则显示。"},
        ]
        self.draft = {
            "summary": "零条时只隐藏收藏数", "terms": [], "bindings": [], "questions": [],
            "acceptance": [{"id": "home", "verification": "test",
                            "verification_hint": "零条时只隐藏收藏数，仍显示消息数。",
                            "evidence": [{"ref": "chat", "quote": "零条时隐藏"},
                                         {"ref": "answer-2", "quote": self.answers[-1]["answer"]}]}],
        }
        self.decisions = [
            {"source_ref": "answer-1", "status": "superseded", "reason": "用户已明确改正前次答复。",
             "superseded_by": "answer-2", "replacement_quote": self.answers[1]["answer"], "acceptance_ids": []},
            {"source_ref": "answer-2", "status": "behavior", "reason": "收藏为零时隐藏且消息仍可见。",
             "superseded_by": "", "replacement_quote": "", "acceptance_ids": ["home"]},
        ]
        self.trace = {}

    def prepare(self):
        docs = [{"name": "主窗口", "segments": [{"id": "chat", "text": "首页显示收藏和消息数，零条时隐藏。"}]}]
        docs.extend({"name": row["source_ref"], "segments": [{"id": row["source_ref"], "text": row["answer"]}]}
                    for row in self.answers)
        plan = {"kind": "python", "profile": "python-unittest", "modules": [], "evidence": []}
        rooms = SimpleNamespace(meter=None, calls=[])

        def call(role, payload, schema):
            self.assertEqual(role, "coordinator")
            rooms.calls.append(role)
            if "proposed_contract" in payload:
                self.assertEqual(payload["requirement_sources"], docs)
                self.assertEqual(payload["clarifications"], self.answers)
                return {"decisions": deepcopy(self.decisions)}
            return deepcopy(self.draft)

        rooms.call = call
        return prepare_contract(rooms, docs, {}, plan, [], trace=self.trace, clarifications=self.answers)

    def test_explicit_replacement_keeps_only_the_new_behavior_under_test(self):
        contract = self.prepare()
        self.assertEqual(contract["decisions"], self.decisions)
        self.assertEqual(contract["acceptance"][0]["refs"], ["chat", "answer-2"])
        self.assertEqual(self.trace["contract_sha256"], sha(canonical(contract)))
        self.assertEqual([row["name"] for row in self.trace["stages"]], ["contract", "check_decisions"])
        with self.assertRaisesRegex(WorkflowError, "home"):
            expected_cases({"cases": []}, {}, contract["acceptance"])

    def test_term_only_explanation_does_not_create_a_behavior(self):
        self.answers[0]["answer"] = "星标是收藏的别名。"
        self.answers[1]["answer"] = "只隐藏收藏数，消息数仍按原规则显示。"
        self.draft["acceptance"][0]["evidence"][1]["quote"] = self.answers[1]["answer"]
        self.draft["terms"] = [{"term": "星标", "meaning": "收藏", "refs": ["answer-1"]}]
        self.decisions[0].update(status="term", reason="纯术语解释。", superseded_by="", replacement_quote="")
        self.assertEqual(self.prepare()["decisions"][0]["status"], "term")

    def test_replacement_needs_a_newer_answer_and_exact_source(self):
        for change in ({"superseded_by": "answer-1"}, {"superseded_by": "answer-3"},
                       {"replacement_quote": "模型编造的替代决定"}):
            old = self.decisions[0].copy()
            self.decisions[0].update(change)
            with self.subTest(change=change), self.assertRaisesRegex(WorkflowError, "替代依据"):
                self.prepare()
            self.decisions[0] = old

    def test_replaced_answer_cannot_still_drive_acceptance(self):
        self.draft["acceptance"][0]["evidence"].append({"ref": "answer-1", "quote": self.answers[0]["answer"]})
        with self.assertRaisesRegex(WorkflowError, "旧决定"):
            self.prepare()

    def test_behavior_cannot_be_downgraded_to_review_or_policy(self):
        for mode in ("policy", "review"):
            self.draft["acceptance"][0]["verification"] = mode
            with self.subTest(mode=mode), self.assertRaisesRegex(WorkflowError, "可执行验收项"):
                self.prepare()

    def test_omission_or_duplicate_decision_rejected(self):
        self.decisions.pop(0)
        with self.assertRaisesRegex(WorkflowError, "逐项覆盖"):
            self.prepare()
        self.decisions.append(deepcopy(self.decisions[0]))
        with self.assertRaisesRegex(WorkflowError, "逐项覆盖"):
            self.prepare()

    def test_pending_questions_do_not_trigger_a_final_verification(self):
        self.draft["questions"] = ["消息数保持什么原规则？"]
        self.assertNotIn("decisions", self.prepare())
        self.assertEqual([row["name"] for row in self.trace["stages"]], ["contract"])
