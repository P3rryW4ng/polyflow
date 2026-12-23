"""The guard counts the exact role text without starting a CLI or accessing a live job."""
import json
import unittest
from unittest.mock import Mock, patch

from common import HERE
import job_usage
import provider_codex as codex
from provider_common import ModelCallError
from rooms import Rooms


LIMIT = 1_048_576


def sized_input(length, letter):
    documents = {"private_note": '私密标记😀"\\\n', "gradle_module_candidates": [""]}
    payload = {"role": "coordinator", "documents": documents}
    documents["gradle_module_candidates"][0] = letter * (length - len(json.dumps(payload, ensure_ascii=False)))
    return documents, json.dumps(payload, ensure_ascii=False)


class CodexInputLimitTests(unittest.TestCase):
    def test_limit_counts_final_text_not_bytes_tokens_or_wire_escapes(self):
        for letter in ("x", "中"):
            with self.subTest(letter=letter):
                documents, expected = sized_input(LIMIT, letter)
                self.assertEqual(len(expected), LIMIT)
                self.assertGreater(len(expected.encode()), LIMIT)
                session = codex.Session.__new__(codex.Session)
                session.disabled_servers = ()
                session.send = Mock()
                session.close = Mock()
                session.observed_usage = Mock(return_value=None)
                session.rpc = Mock(side_effect=[
                    {}, {"model": "primary", "modelProvider": "openai", "instructionSources": [],
                         "approvalPolicy": "never", "thread": {"id": "t", "ephemeral": True}},
                    {"data": []}, ModelCallError("end of fixture")])
                with patch.object(codex, "Session", return_value=session), self.assertRaisesRegex(
                        ModelCallError, "end of fixture"):
                    codex.execute(".", "primary", "coordinator", documents, {}, "instructions")
                method, params = session.rpc.call_args.args
                self.assertEqual(method, "turn/start")
                self.assertEqual(params["input"], [{"type": "text", "text": expected}])

    def test_one_character_over_stops_before_session_creation(self):
        for letter in ("x", "中"):
            with self.subTest(letter=letter), patch.object(codex, "Session") as session:
                docs, text = sized_input(LIMIT + 1, letter)
                self.assertEqual(len(text), LIMIT + 1)
                with self.assertRaises(ModelCallError) as caught:
                    codex.execute(".", "primary", "coordinator", docs, {}, "instructions")
                session.assert_not_called()
                error = caught.exception
                self.assertEqual(error.kind, "input_too_large")
                self.assertEqual(error.usage["total_tokens"], 0)
                for public in ("协调者", "Android 模块发现", "1048577", "1048576", "分批", "未启动"):
                    self.assertIn(public, error.public_message)
                for private in ("私密标记", "private_note", "gradle_module_candidates"):
                    self.assertNotIn(private, error.public_message)

    def test_rooms_records_zero_usage_and_does_not_retry_or_fall_back(self):
        meter = job_usage.initial()
        rooms = Rooms(HERE/"sample-project", {"coordinator": {
            "backend": "codex", "model": "primary", "fallback_model": "backup"}},
            meter=job_usage.JobMeter(meter, lambda: None))
        schema = {"type": "object", "properties": {}, "required": [], "additionalProperties": False}
        with patch("providers.binary", return_value="/mock/codex"), patch.object(codex, "Session") as session, \
                patch("model_recovery.time.sleep") as sleep, self.assertRaises(ModelCallError) as caught:
            rooms.call("coordinator", {"gradle_module_candidates": ["x" * LIMIT]}, schema)
        self.assertEqual(caught.exception.kind, "input_too_large")
        sleep.assert_not_called()
        session.assert_not_called()
        self.assertEqual([r["requested_model"] for r in rooms.calls], ["primary"])
        report = job_usage.summary({"state": "running", "_meter": meter}, details=True)
        for field in ("total_tokens", "technical_retry_calls", "retry_wait_ms"):
            self.assertEqual(report["total"][field], 0)

    def test_catalog_and_proof_labels_expose_only_the_stage(self):
        for key in ("gradle_module_catalog", "gradle_module_proofs"):
            with self.subTest(key=key), patch.object(codex, "Session") as session, self.assertRaises(
                    ModelCallError) as caught:
                codex.execute(".", "primary", "coordinator", {key: "x" * LIMIT}, {}, "")
            session.assert_not_called()
            self.assertIn("Android 模块发现", caught.exception.public_message)
            self.assertNotIn(key, caught.exception.public_message)

    def test_direct_turn_start_guard_never_sends_an_oversize_text(self):
        session = codex.Session.__new__(codex.Session)
        session.send = Mock()
        session.seq = 0
        with self.assertRaises(ModelCallError) as caught:
            session.rpc("turn/start", {"input": [{"type": "text", "text": "x" * (LIMIT + 1)}]})
        self.assertEqual(caught.exception.kind, "input_too_large")
        session.send.assert_not_called()
        self.assertEqual(session.seq, 0)

    def rpc_error(self, message, method="turn/start"):
        session = codex.Session.__new__(codex.Session)
        session.input_stage = "测试者"
        session.seq = 0
        session.send = Mock()
        session.next = Mock(return_value={"id": 1, "error": {
            "code": -32602, "message": message, "data": {"additionalDetails": "私密内容"}}})
        with self.assertRaises(ModelCallError) as caught:
            session.rpc(method, {"input": [{"type": "text", "text": "私密内容" * 8}]})
        self.assertNotIn("私密内容", caught.exception.public_message)
        self.assertNotIn("账户", caught.exception.public_message)
        return caught.exception

    def test_smaller_rpc_limit_is_identified_without_echoing_server_data(self):
        error = self.rpc_error("Input exceeds the maximum length of 31 characters.")
        self.assertEqual(error.kind, "input_too_large")
        for public in ("测试者", "32 个字符", "31 个字符", "turn/start", "分批"):
            self.assertIn(public, error.public_message)
        self.assertNotIn("本地拦截", error.public_message)

    def test_other_rpc_errors_never_echo_messages_or_guess_a_login_failure(self):
        text = "Input exceeds the maximum length of 31 characters."
        for message, method in ((text + "私密内容", "turn/start"), (text, "thread/start"),
                                ("serverOverloaded 私密内容", "turn/start"), (None, "turn/start")):
            error = self.rpc_error(message, method)
            self.assertEqual(error.kind, "provider_error")
            self.assertIn(method, error.public_message)
            self.assertNotIn("超限", error.public_message)


if __name__ == "__main__":
    unittest.main()
