"""Ordinary replies reuse the job, immutable sources, and the original meter."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from common import ROLES, WorkflowError, read, save, sha
import chat_session
import server


class OrdinaryClarificationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        self.workspace = root / "project"
        self.workspace.mkdir()
        (self.workspace / "home.py").write_text("def rows(saved, messages):\n    return [saved, messages]\n")
        tests = self.workspace / "tests"
        tests.mkdir()
        (tests / "test_home.py").write_text("import unittest\n")
        self.inputs = root / "input"
        self.inputs.mkdir()
        self.attachment = self.inputs / "rule.md"
        self.attachment.write_text("# Home\n\n## Rule\nHide a zero count.\n")
        self.state = root / "state"
        self.state.mkdir()
        self.config = {"workspace": str(self.workspace), "input_root": str(self.inputs),
                       "roles": {role: {"backend": "codex", "model": "stub"} for role in ROLES}}
        save(self.state / "config.json", self.config)
        self.identity = str(uuid4())
        self.answer = "Hide saved items only. Keep messages visible."
        self.launches = []
        self.roles = []
        self.env = patch.dict("os.environ", POLYFLOW_STATE=str(self.state))
        self.env.start()
        self.addCleanup(self.env.stop)
        launch = patch.object(server, "_launch_worker", side_effect=self.launch)
        launch.start()
        self.addCleanup(launch.stop)
        roles = patch("providers.call_role", side_effect=self.role)
        roles.start()
        self.addCleanup(roles.stop)

    def launch(self, job, active, initial):
        self.launches.append(job.name)
        server.work(job.name)

    def role(self, backend, model, role, docs, schema):
        self.roles.append(role)
        self.assertEqual(role, "coordinator")
        if "clarifications" not in docs:
            return {"summary": "Hide an unspecified count", "acceptance": [], "terms": [],
                    "bindings": [], "questions": ["Hide the saved count or the messages count?"]}, {}
        self.assertEqual(docs["clarifications"][0]["answer"], self.answer)
        self.assertEqual(docs["clarifications"][0]["source_ref"], "answer-1")
        self.assertEqual(docs["requirement_sources"][:-1], self.frozen)
        original_rule = next(row["id"] for row in self.frozen[1]["segments"] if "Hide a zero count." in row["text"])
        return {"summary": "Hide the saved count", "terms": [], "bindings": [], "questions": [],
                "acceptance": [{"id": "A", "verification": "test", "verification_hint": "Show messages at zero.",
                                "evidence": [{"ref": "answer-1", "quote": self.answer},
                                             {"ref": original_rule, "quote": "Hide a zero count."}]}]}, {}

    def start(self):
        chat_session.control("chat_on", self.state, self.identity, server.status)
        result = chat_session.dispatch_job(self.state, self.identity, None,
            {"title": "Apply the attachment", "files": ["rule.md"]}, server.start_job)
        self.run_id = result["run_id"]
        self.artifacts = self.state / "jobs" / self.run_id / "artifacts"
        self.frozen = read(self.artifacts / "sources.json")
        self.question = result["result"]["question_id"]
        self.assertEqual(result["result"]["status"], "needs_clarification")
        return result

    def test_answer_preserves_sources_and_retries_do_not_restart(self):
        before = self.start()
        self.attachment.write_text("Edited outside the workspace after asking.")
        pending = chat_session.control("chat_status", self.state, self.identity, server.status)
        self.assertEqual(pending["pending_question"]["question_id"], self.question)
        self.assertIn("Hide the saved count", pending["reply"])
        self.assertEqual(self.roles, ["coordinator"])
        status = chat_session.answer_bound_job
        with self.assertRaisesRegex(ValueError, "没有绑定工单"):
            status(self.state, str(uuid4()), self.question, self.answer, server.answer_job)
        # Stop at the mocked delivery boundary after exercising the actual coordinator and worker.
        with patch("workflow.run_generic", return_value={"status": "adapter_needed"}):
            accepted = status(self.state, self.identity, self.question, self.answer, server.answer_job)
        self.assertEqual(accepted["run_id"], before["run_id"])
        self.assertEqual(accepted["result"]["status"], "adapter_needed", accepted)
        self.assertEqual(accepted["result"]["clarifications"][0]["answer"], self.answer)
        retry = status(self.state, self.identity, self.question, self.answer, server.answer_job)
        self.assertEqual(retry["run_id"], self.run_id)
        with self.assertRaisesRegex(ValueError, "已收到其他答复"):
            status(self.state, self.identity, self.question, "Hide both.", server.answer_job)
        self.assertEqual(self.launches, [self.run_id, self.run_id])
        self.assertEqual(self.roles, ["coordinator", "coordinator"])
        self.assertEqual(server.get_usage(self.run_id)["usage"]["total"]["calls"], 2)
        answer_source = read(self.artifacts / "sources.json")[-1]
        self.assertEqual(answer_source["sha256"], sha(self.answer.encode()))
        self.assertEqual(answer_source["segments"], [{"id": "answer-1", "text": self.answer}])
        history = read(self.artifacts / "clarifications.json")
        self.assertEqual(history[0]["contract_before_answer"]["questions"], before["result"]["questions"])
        contract = read(self.artifacts / "contract.json")
        self.assertEqual(contract["acceptance"][0]["evidence"][0]["document"], "用户答复 1")

    def test_tampered_sources_reject_answer_before_launch(self):
        self.start()
        path = self.artifacts / "sources.json"
        path.write_bytes(path.read_bytes() + b" ")
        with self.assertRaisesRegex(WorkflowError, "已固定"):
            server.answer_job(self.run_id, self.question, self.answer)
        self.assertEqual(self.launches, [self.run_id])
        self.assertEqual(server.status(self.run_id)["result"]["status"], "needs_clarification")

    def test_changed_project_stops_before_a_second_call(self):
        self.start()
        (self.workspace / "home.py").write_text("def rows(saved, messages):\n    return []\n")
        result = server.answer_job(self.run_id, self.question, self.answer)
        self.assertEqual(result["result"]["status"], "blocked")
        self.assertIn("基线已改变", result["result"]["reason"])
        self.assertEqual(self.roles, ["coordinator"])
