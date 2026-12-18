"""Pure planning tests use a single isolated coordinator double and no Git state."""
from copy import deepcopy
import unittest
from unittest.mock import Mock

from common import WorkflowError
from graph_plan import TASK_IDS, integration, leaves, split, waves


def task(key, parents=()):
    return {"id": key, "title": "Requirement " + key, "depends_on": list(parents),
            "dependency_reason": "uses the public formatter" if parents else "",
            "acceptance": [{"id": key + "1", "verification": "test", "verification_hint": "observe output",
                            "evidence": [{"ref": "chat", "quote": "今天发货", "heading_path": []}]}]}


class GraphPlanningTests(unittest.TestCase):
    def setUp(self):
        self.tasks = [task("C", ["A"]), task("A"), task("B", ["A"])]
        self.docs = [{"name": "主窗口", "segments": [{"id": "chat", "text": "发货天数为零时显示今天发货。"}]}]
        self.rooms = Mock()

    def prepare(self, *, questions=(), prior=(), legacy=False):
        self.rooms.call.return_value = {"tasks": self.tasks, "questions": list(questions)}
        return split(self.rooms, self.docs, {"profile": "python-unittest", "modules": [], "evidence": []},
                     {}, [], prior, legacy=legacy)

    def test_dependency_levels_and_final_gate_are_deterministic(self):
        before = deepcopy(self.tasks)
        tasks, questions = self.prepare()
        self.assertEqual(self.tasks, before)
        self.assertEqual(questions, [])
        self.assertEqual([t["id"] for t in tasks], list("ABC"))
        self.assertEqual(waves(tasks), [["A"], ["B", "C"]])
        self.assertEqual(leaves(tasks), ["B", "C"])
        self.assertEqual(integration(tasks), {"id": "D", "depends_on": ["B", "C"], "title": "整体回归与终审"})
        self.assertEqual(tasks[0]["contract"]["acceptance"][0]["refs"], ["chat"])
        self.assertEqual(self.rooms.call.call_count, 1)
        role, _, schema = self.rooms.call.call_args.args
        self.assertEqual(role, "coordinator")
        ids = schema["properties"]["tasks"]["items"]["properties"]["id"]["enum"]
        self.assertEqual(ids, list("ABCDEFGHIJK"))

    def test_forward_reference_join_and_dynamic_dependency(self):
        tasks = [task("A", ["C", "B"]), task("B"), task("C"), task("D", ["A"])]
        self.assertEqual(waves(tasks), [["B", "C"], ["A"], ["D"]])
        tasks[2]["depends_on"] = ["B"]
        self.assertEqual(waves(tasks), [["B"], ["C"], ["A"], ["D"]])
        self.assertEqual(integration(tasks)["depends_on"], ["D"])

    def test_one_and_eleven_tasks(self):
        for keys, terminal in (("A", "B"), (TASK_IDS, "L")):
            self.tasks = [task(k) for k in keys]
            tasks, _ = self.prepare()
            self.assertEqual(waves(tasks), [list(keys)])
            self.assertEqual(integration(tasks)["id"], terminal)

    def test_invalid_graphs_rejected_before_execution(self):
        for invalid in ([], [task("A"), task("C")], [task("A"), task("A")], [task("A", ["A"])],
                        [task("A", ["B"])], [task("A", ["B", "B"]), task("B")],
                        [task("A", ["B"]), task("B", ["C"]), task("C", ["A"])],
                        [task(k) for k in "ABCDEFGHIJKL"]):
            with self.subTest(ids=[t["id"] for t in invalid]), self.assertRaises(WorkflowError):
                self.tasks = invalid
                self.prepare()

    def test_title_dependency_and_acceptance_checks(self):
        for key, value in (("title", "  Requirement A "), ("title", " "), ("dependency_reason", "")):
            with self.subTest(key=key, value=value), self.assertRaises(WorkflowError):
                self.tasks = [task("A"), {**task("B", ["A"]), key: value}]
                self.prepare()
        for change in ({"id": "A1"}, {"verification": "policy"},
                       {"evidence": [{"ref": "chat", "quote": "未经要求的功能", "heading_path": []}]}):
            with self.subTest(change=change), self.assertRaises(WorkflowError):
                self.tasks = [task("A"), task("B")]
                self.tasks[1]["acceptance"][0].update(change)
                self.prepare()

    def test_questions_wait_and_answer_needs_verbatim_reference(self):
        self.tasks = []
        questions = ["两种提示同时命中时哪项优先？"]
        self.assertEqual(self.prepare(questions=questions), ([], questions))
        with self.assertRaises(WorkflowError):
            self.prepare(questions=[" "])
        self.tasks = [task("A"), task("B")]
        self.docs.append({"name": "用户答复 1", "segments": [{"id": "answer-1", "text": "待打包优先。"}]})
        with self.assertRaisesRegex(WorkflowError, "遗漏"):
            self.prepare(prior=questions)
        self.tasks[1]["acceptance"][0]["evidence"].append(
            {"ref": "answer-1", "quote": "待打包优先。", "heading_path": []})
        tasks, _ = self.prepare(prior=questions)
        self.assertEqual(tasks[1]["contract"]["acceptance"][0]["refs"], ["chat", "answer-1"])
        self.assertEqual(self.rooms.call.call_args.args[1]["prior_questions"], questions)

    def test_original_two_task_split_is_opt_in(self):
        with self.assertRaisesRegex(WorkflowError, "两个编号"):
            self.prepare(legacy=True)
        self.tasks = [task("A"), task("B", ["A"])]
        tasks, _ = self.prepare(legacy=True)
        self.assertEqual(tasks[1]["depends_on"], ["A"])
        _, docs, schema = self.rooms.call.call_args.args
        self.assertIn("恰好两项", docs["role_contract"])
        self.assertEqual(schema["properties"]["tasks"]["items"]["properties"]["id"]["enum"], ["A", "B"])
