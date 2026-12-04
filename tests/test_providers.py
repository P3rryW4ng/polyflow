"""Metadata, isolation boundaries and role receipt regression tests (no inference)."""
import os
import time
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import provider_claude as claude
import provider_codex as codex
import providers
from provider_common import ModelCallError


SCHEMA = {"type": "object", "properties": {"checks": {"type": "array", "items": {"type": "boolean"}}},
          "required": ["checks"], "additionalProperties": False}
ID = "claude-example-3-5"
DOCS = {"role_contract": "public rules", "private_note": "own"}


class ClaudeControl:
    def __init__(self):
        self.replies = {
            "initialize": {"commands": [], "agents": [], "current_permission_mode": "dontAsk",
                           "models": [{"value": "default", "resolvedModel": ID}]},
            "mcp_status": {"mcpServers": []},
            "get_context_usage": {"model": ID, "agents": [], "mcpTools": [], "memoryFiles": []},
        }
        self.sent = []

    def control(self, name, **kwargs):
        if name == "get_context_usage":
            assert kwargs == {"detail": "summary"}
        return self.replies[name]

    def send(self, msg):
        self.sent.append(msg)

    def close(self):
        pass


class ProvidersTests(unittest.TestCase):
    def test_codex_counts_the_latest_attested_thread_snapshot_once(self):
        session = codex.Session.__new__(codex.Session)
        session.deadline = time.monotonic() + 5
        session.events = Mock()
        session.thread_id = "thread"
        session.turn_id = session.finished = session.usage = session.usage_turn_id = None

        def snapshot(turn, tokens):
            session.events.get.return_value = {"method": "thread/tokenUsage/updated", "params": {
                "threadId": "thread", "turnId": turn, "tokenUsage": {"total": tokens, "last": {"totalTokens": 3}}}}
            session.next()

        raw = {"inputTokens": 90, "outputTokens": 10, "totalTokens": 100,
               "cachedInputTokens": 70, "cacheWriteInputTokens": 5, "reasoningOutputTokens": 2}
        snapshot("first", raw)
        self.assertIsNone(session.observed_usage())  # an event can precede the turn/start reply
        session.turn_id = "first"
        self.assertFalse(session.observed_usage()["complete"])
        snapshot("first", dict(raw, inputTokens=93, totalTokens=103))
        snapshot("another", raw)
        session.finished = {"id": "first", "status": "completed"}
        self.assertEqual(session.observed_usage(), {"input_tokens": 93, "output_tokens": 10, "total_tokens": 103,
                         "cached_input_tokens": 70, "cache_write_input_tokens": 5, "reasoning_output_tokens": 2})
        for invalid in ({"totalTokens": 0}, dict(raw, totalTokens=True), dict(raw, inputTokens=-1)):
            snapshot("first", invalid)
            self.assertIsNone(session.observed_usage())

    def test_unavailable_codex_event_reports_only_a_known_category(self):
        session = codex.Session.__new__(codex.Session)
        session.deadline = time.monotonic() + 5
        session.thread_id = "test"
        session.events = Mock()
        for kind, label in [("commandExecution", "commandExecution"), ("private label", "其他事件")]:
            session.events.get.return_value = {"method":"item/started", "params":{
                "threadId":"test", "item":{"type":kind, "text":"private arguments"}}}
            with self.assertRaises(ModelCallError) as error:
                session.next()
            self.assertIn(label, str(error.exception))
            self.assertNotIn("private", str(error.exception))

    def test_catalog_aliases_are_resolved_and_do_not_prove_inference(self):
        rows = claude.model_rows([{"value": "default", "resolvedModel": ID}, {"value": "sonnet", "resolvedModel": ID},
                                  {"value": "old-selection", "displayName": "an unresolved alias"}])
        self.assertEqual(rows[0], {"id": ID, "kind": "model", "aliases": ["default", "sonnet"],
                                   "default": True, "availability": "unverified"})
        self.assertEqual(rows[1]["kind"], "alias")

    def test_isolated_environment_preserves_cli_identity_without_inspecting_or_rendering_value(self):
        with patch.dict(os.environ, {"ANTHROPIC_API_KEY": "not-a-credential", "NODE_OPTIONS": "unexpected-argument"}):
            args = claude.isolated_command("/usr/bin/claude", "/tmp/empty", "auth", "status")
        self.assertNotIn("not-a-credential", args)
        self.assertNotIn("unexpected-argument", args)
        self.assertIn("NODE_OPTIONS", args)
        self.assertIn("--bare", args)
        self.assertIn("CLAUDE_AGENT_SDK_DISABLE_BUILTIN_AGENTS=1", args)

    def test_private_input_is_never_sent_on_failed_preflight(self):
        for check, field, value in [("initialize", "agents", ["extra"]),
                                    ("mcp_status", "mcpServers", [{}]),
                                    ("get_context_usage", "memoryFiles", [{"path": "foreign-note"}]),
                                    ("get_context_usage", "systemTools", [{"name": "Read"}])]:
            with self.subTest(check=field):
                session = ClaudeControl()
                session.replies[check][field] = value
                with patch.object(claude, "auth", return_value="signed_in"), patch.object(claude, "Stream", return_value=session):
                    with self.assertRaises(ModelCallError):
                        claude.execute("claude", "/tmp/isolated", ID, "reviewer", DOCS, SCHEMA, "role instructions")
                self.assertEqual(session.sent, [])

    def test_absent_credential_rejects_before_starting_a_role(self):
        with patch.object(claude, "auth", return_value="signed_out"), patch.object(claude, "Stream") as stream:
            with self.assertRaisesRegex(ModelCallError, "未登录"):
                claude.execute("claude", "/tmp", ID, "reviewer", DOCS, SCHEMA, "instructions")
            stream.assert_not_called()

    def test_unresolved_alias_is_rejected_before_call(self):
        with self.assertRaisesRegex(ModelCallError, "具体模型"):
            claude.execute("claude", "/tmp", "sonnet", "reviewer", DOCS, SCHEMA, "instructions")

    def test_checked_response_id_and_model_and_fresh_session(self):
        with tempfile.TemporaryDirectory() as cwd:
            init = {"type": "system", "subtype": "init", "session_id": "one", "model": ID, "cwd": cwd,
                    "permissionMode": "dontAsk", "tools": ["StructuredOutput"], "mcp_servers": [],
                    "slash_commands": [], "skills": [], "plugins": []}
            reply = {"type": "assistant", "session_id": "one", "message": {"id": "msg_1", "model": ID,
                     "content": [{"type": "tool_use", "name": "StructuredOutput", "input": {"checks": [True]}}]}}
            result = {"type": "result", "session_id": "one", "subtype": "success", "is_error": False,
                      "uuid": "turn_1", "modelUsage": {ID: {}}, "structured_output": {"checks": [True]}}
            stream = Mock()
            stream.receive.side_effect = [init, reply, result]
            value, receipt = claude.result_receipt(stream, cwd, ID, "reviewer", DOCS)
            self.assertEqual(value, {"checks": [True]})
            self.assertEqual(receipt["model_source"], "assistant.message.model")
            self.assertEqual(receipt["response_id"], "msg_1")
            self.assertEqual(receipt["reachable_mcp_services"], 0)
            self.assertNotIn("public rules", repr(receipt))
            self.assertIsNone(receipt["usage"])
            raw = {"input_tokens": 10, "cache_creation_input_tokens": 4, "cache_read_input_tokens": 20,
                   "output_tokens": 8, "unknown_vendor_string": "private fields"}
            per_model = {ID: {"inputTokens": 10, "cacheCreationInputTokens": 4, "cacheReadInputTokens": 20,
                              "outputTokens": 8}}
            expected = {"input_tokens": 34, "cached_input_tokens": 20, "cache_write_input_tokens": 4,
                        "output_tokens": 8, "total_tokens": 42, "reasoning_output_tokens": None}
            piece = dict(reply, message={**reply["message"], "usage": raw})
            for end in (dict(result, usage=raw, modelUsage=per_model), dict(result, modelUsage=per_model)):
                stream.receive.side_effect = [init, piece, piece, end]
                _, collected = claude.result_receipt(stream, cwd, ID, "reviewer", DOCS)
                self.assertEqual(collected["usage"], expected)
            stream.receive.side_effect = [init, dict(result, usage=raw, subtype="error", is_error=True)]
            with self.assertRaises(ModelCallError) as failed:
                claude.result_receipt(stream, cwd, ID, "reviewer", DOCS)
            self.assertEqual(failed.exception.usage, expected)
            self.assertEqual(failed.exception.kind, "provider_error")
            stream.receive.side_effect = [init, piece, dict(result, usage=raw, structured_output=None, result="{")]
            with self.assertRaises(ModelCallError) as invalid:
                claude.result_receipt(stream, cwd, ID, "reviewer", DOCS)
            self.assertEqual(invalid.exception.kind, "invalid_delivery")
            self.assertEqual(invalid.exception.usage, expected)
            stream.receive.side_effect = [init, piece, piece, ModelCallError("disconnected")]
            with self.assertRaises(ModelCallError) as partial:
                claude.result_receipt(stream, cwd, ID, "reviewer", DOCS)
            self.assertEqual(partial.exception.usage, {**expected, "complete": False})
            for events in ([dict(init, tools=["Bash"])], [init, dict(reply, session_id="foreign")],
                           [init, dict(reply, message={"model": "other", "id": "msg_1"})],
                           [init, reply, dict(result, modelUsage={"other": {}})]):
                stream.receive.side_effect = events
                with self.assertRaises(ModelCallError):
                    claude.result_receipt(stream, cwd, ID, "reviewer", DOCS)

    def test_roles_verify_nested_schema_after_model_and_accept_different_document_shapes(self):
        for role in providers.INSTRUCTIONS:
            with self.subTest(role=role), patch.object(providers, "binary", return_value="/fake/codex"), patch.object(
                    providers.codex, "execute", return_value=({"checks": [False]}, {"role": role})):
                result, _ = providers.call_role("codex", "example", role, {"private_note": "one"}, SCHEMA)
                self.assertEqual(result["checks"], [False])
        with patch.object(providers, "binary", return_value="/fake/codex"), patch.object(
                providers.codex, "execute", return_value=({"checks": ["true"]}, {"usage": {"total_tokens": 5}})):
            with self.assertRaisesRegex(ModelCallError, "类型") as rejected:
                providers.call_role("codex", "example", "developer", DOCS, SCHEMA)
            self.assertEqual(rejected.exception.usage, {"total_tokens": 5})
            self.assertEqual(rejected.exception.kind, "invalid_delivery")

    def test_absent_or_unavailable_provider_is_not_guessed(self):
        with patch.object(providers, "binary", return_value=None):
            row = providers.discover_one("codex")
        self.assertFalse(row["installed"])
        self.assertEqual(row["models"], [])
        self.assertEqual(row["auth_status"], "unknown")

    def test_codex_catalog_paginates_and_never_starts_thread_or_inference(self):
        session = Mock()
        session.rpc.side_effect = [{}, {"data": [{"model": "example-a", "isDefault": True}], "nextCursor": "next"},
                                   {"data": [{"model": "example-b", "isDefault": False}], "nextCursor": None}]
        with patch.object(codex, "Session", return_value=session):
            models = codex.catalog("/tmp")
        self.assertEqual([x["id"] for x in models], ["example-a", "example-b"])
        self.assertEqual([c.args[0] for c in session.rpc.call_args_list], ["initialize", "model/list", "model/list"])
        session.close.assert_called_once()

    def test_codex_turn_timeout_is_optional_and_validated_before_opening_a_session(self):
        option = "POLYFLOW_CODEX_TURN_TIMEOUT_SECONDS"
        with patch.dict(os.environ):
            os.environ.pop(option, None)
            for setting, expected in ((None, None), ("420", 420)):
                if setting is not None:
                    os.environ[option] = setting
                with patch.object(codex, "Session") as session:
                    codex.execute("/tmp", "example", "developer", DOCS, SCHEMA, "instructions")
                    self.assertEqual(session.return_value.run.call_args.args[-1], expected)
            for setting in ("0", "901", "1.5", "no", ""):
                os.environ[option] = setting
                with patch.object(codex, "Session") as session, self.assertRaisesRegex(ModelCallError, option):
                    codex.execute("/tmp", "example", "developer", DOCS, SCHEMA, "instructions")
                session.assert_not_called()

    def test_codex_refuses_role_data_before_disabling_inherited_services(self):
        class Fake(codex.Session):
            def __init__(self):
                self.disabled_servers = set()
                self.thread_id = self.turn_id = self.finished = None

            def rpc(self, name, params):
                if name == "initialize":
                    return {}
                if name == "thread/start":
                    self.start = params
                    return {"model": "example", "modelProvider": "openai", "instructionSources": [],
                            "approvalPolicy": "never", "thread": {"id": "t", "ephemeral": True}}
                if name == "mcpServerStatus/list":
                    return {"data": [{"name": "private", "tools": {"host": {}}, "runtimeStatus": "ready"}]}
                self.fail("unexpected turn")

            def send(self, _message):
                pass
        session = Fake()
        with self.assertRaises(codex.InheritedServers):
            session.run("/tmp", "coordinator", "example", {"documents": DOCS}, SCHEMA, "instructions")
        self.assertEqual(session.start["environments"], [])
        self.assertEqual(session.start["dynamicTools"], [])
        self.assertFalse(session.start["allowProviderModelFallback"])


if __name__ == "__main__":
    unittest.main()
