"""Feed synthetic app-server frames into the transport. No CLI or network access."""
import io
import json
import os
import queue
import subprocess
import sys
import time
import unittest
from unittest.mock import Mock, patch

import provider_codex as codex
from provider_common import ModelCallError, reconnect_notice


READY = [
    {"id": 1, "result": {}},
    {"id": 2, "result": {"model": "primary", "modelProvider": "openai", "instructionSources": [],
                         "approvalPolicy": "never", "thread": {"id": "thread", "ephemeral": True}}},
    {"id": 3, "result": {"data": []}},
]
START = {"id": 4, "result": {"turn": {"id": "turn", "status": "inProgress"}}}
BUSY = {"codexErrorInfo": "serverOverloaded", "message": "private server details"}
NOTICE = {"threadId": "thread", "turnId": "turn", "willRetry": True, "error": BUSY}


def completed(error=None, tid="turn"):
    return {"method": "turn/completed", "params": {"threadId": "thread", "turn": {
        "id": tid, "status": "failed" if error else "completed", "error": error}}}


def disconnect(code=None, **fields):
    # Codex 0.167.1 may forward a dropped SSE response without any upstream
    # error code beyond this typed notification, even for an overloaded server.
    error = {"message": "Reconnecting... 1/1", "additionalDetails": "private",
             "codexErrorInfo": {"responseStreamDisconnected": {"httpStatusCode": code}}}
    return {"method":"error", "params":dict(NOTICE, error={**error, **fields})}


class CodexReliabilityTests(unittest.TestCase):
    def execute(self, *events, stops=True):
        wire = b"".join(json.dumps(x).encode() + b"\n" for x in READY + list(events))
        self.process = Mock(stdin=io.BytesIO(), stdout=io.BytesIO(wire))
        self.process.poll.side_effect = [None, 0 if stops else None]
        with patch.object(codex.Session, "send"), patch.dict(os.environ, {"ROLE_CODEX_BIN": sys.executable}), patch.object(
                codex.subprocess, "Popen", return_value=self.process):
            return codex.execute(".", "primary", "coordinator", {"private_note": "secret"}, {}, "")

    def failure(self, kind, *events, stops=True):
        with self.assertRaises(ModelCallError) as caught:
            self.execute(*events, stops=stops)
        error = caught.exception
        self.assertEqual(error.kind, kind)
        self.assertNotIn("private", error.public_message)
        self.process.terminate.assert_called_once()
        self.process.wait.assert_called_once()
        return error

    def test_busy_error_stops_cli_before_the_outer_scheduler_can_retry(self):
        usage = {"method": "thread/tokenUsage/updated", "params": {"threadId": "thread",
                 "turnId": "turn", "tokenUsage": {"total": {"inputTokens": 8, "outputTokens": 1,
                                                           "totalTokens": 9}}}}
        busy = dict(BUSY, retryAfterMs=316997)
        error = self.failure("server_overloaded", START, usage,
                             {"method": "error", "params": dict(NOTICE, error=busy)})
        self.assertEqual(error.retry_after_seconds, 317)
        self.assertEqual(error.usage["total_tokens"], 9)
        self.assertFalse(error.usage["complete"])
        self.assertTrue(self.process.stdin.closed)
        self.assertTrue(self.process.stdout.closed)

    def test_failed_turn_and_early_event_require_matching_identity(self):
        for event in (completed(BUSY), {"method": "turn/failed", "params": NOTICE}):
            self.assertIsNone(self.failure("server_overloaded", START, event).retry_after_seconds)
        self.failure("server_overloaded", {"method": "error", "params": NOTICE}, START)
        self.failure("provider_error", START, completed(BUSY, tid="other"))
        for wrong in (dict(threadId="other"), dict(turnId="other"), dict(willRetry="true")):
            self.failure("provider_error", START, {"method": "error", "params": dict(NOTICE, **wrong)})
        self.failure("provider_error", {"method": "error", "params": dict(NOTICE, turnId="other")}, START)

    def test_overload_respects_longest_structured_delay_on_envelope(self):
        for will_retry in (True, False):
            event = {"method":"error", "params":dict(NOTICE, willRetry=will_retry,
                     retryAfterSeconds=321, error=dict(BUSY, retryAfterSeconds=2))}
            self.assertEqual(self.failure("server_overloaded", START, event).retry_after_seconds, 321)
        for event in (completed(BUSY), {"method":"turn/failed","params":dict(NOTICE)}):
            event["params"]["retryAfterMs"] = 320001
            self.assertEqual(self.failure("server_overloaded", START, event).retry_after_seconds, 321)
        self.assertEqual(self.failure("server_overloaded", START, completed(dict(BUSY, retryAfterSeconds=315))).retry_after_seconds, 315)

    def test_rpc_busy_and_delay_metadata(self):
        self.failure("server_overloaded", {"id": 4, "error": {"code": -32001, "message": "private"}})
        for hint, expected in [(2, 2), (2.01, 3), ("2", None), (True, None), (-1, None)]:
            rpc = {"code": -32000, "data": dict(BUSY, retryAfterSeconds=hint)}
            err = self.failure("server_overloaded", {"id": 4, "error": rpc})
            self.assertEqual(err.retry_after_seconds, expected)

    def test_no_retry_for_auth_quota_protocol_errors_or_text_only(self):
        for tag in ("unauthorized", "usageLimitExceeded", "rateLimitExceeded",
                    "modelNotFound", "badRequest", {"httpConnectionFailed": {"httpStatusCode": 429}}, None):
            error = {"codexErrorInfo": tag, "message": "server_overloaded retry after 10 private"}
            self.failure("provider_error", START, completed(error))
            self.failure("provider_error", START, {"method": "error", "params": dict(
                NOTICE, willRetry=False, error=error)})
        for code in (401, 403, 429, -32602):
            self.failure("provider_error", {"id": 4, "error": {"code": code, "message": "serverOverloaded"}})
        for protected in ({"codexErrorInfo": "usageLimitExceeded"}, dict(BUSY, httpStatusCode=429)):
            self.failure("provider_error", START, {"method": "error", "params": dict(NOTICE, error=protected)},
                         completed(BUSY))
        self.failure("provider_error", START)  # premature EOF
        self.failure("invalid_delivery", START, completed())
        result, _ = self.execute(START, {"method": "item/completed", "params": {"threadId": "thread",
                                 "item": {"type": "agentMessage", "text": json.dumps(BUSY)}}}, completed())
        self.assertEqual(result, BUSY)

    def test_structured_denial_takes_precedence_over_client_retries(self):
        for reason in ("httpConnectionFailed", "responseStreamConnectionFailed", "responseStreamDisconnected"):
            for code in (401, 403, 429):
                info = {reason: {"httpStatusCode": code}}
                event = {"method": "error", "params": dict(NOTICE, error={"codexErrorInfo": info})}
                self.failure("provider_error", START, event, completed(BUSY))
                self.failure("provider_error", event, {"method": "error", "params": NOTICE}, START)

    def test_cli_reconnect_emits_no_text_and_allows_same_turn_to_finish(self):
        message = {"method":"item/completed", "params":{"threadId":"thread",
                   "item":{"type":"agentMessage", "text":'{"ok":true}'}}}
        for beginning in ((START, disconnect(503)), (disconnect(), START)):
            notify = Mock()
            current = reconnect_notice.set(notify)
            try:
                result, receipt = self.execute(*beginning, message, completed())
                self.assertEqual(result, {"ok":True})
                self.assertEqual(receipt["turn_id"], "turn")
                notify.assert_called_once_with()
                wrong = disconnect()
                wrong["params"]["turnId"] = "other"
                self.failure("provider_error", wrong, START)
                self.failure("provider_error", START, disconnect(429))
                notify.assert_called_once_with()
            finally:
                reconnect_notice.reset(current)

    def test_finished_disconnect_honors_delay_and_remains_bound_to_turn(self):
        for code in (502, 503, 504, None):
            final = disconnect(code, retryAfterSeconds=45)
            final["params"]["willRetry"] = False
            err = final["params"]["error"]
            for ending in (final, completed(err)):
                self.assertEqual(self.failure("stream_disconnected", START, ending).retry_after_seconds, 45)
            self.failure("provider_error", START, completed(err, "other"))
        for code in (401, 403, 429, 400):
            self.failure("provider_error", START, completed(disconnect(code)["params"]["error"]))

    def test_disconnect_still_pending_at_deadline_preserves_remaining_hint(self):
        for status, fields, expected in [(None, {}, None), (503, {"retryAfterMs":342997}, 193)]:
            session = codex.Session.__new__(codex.Session)
            session.thread_id, session.turn_id = "thread", "turn"
            session.deadline = time.monotonic() + 10
            session.events = Mock()
            session.events.get.side_effect = (disconnect(status, **fields), queue.Empty)
            with patch.object(codex.time, "monotonic_ns", side_effect=[0, 150_000_000_000]):
                session.next()
                with self.assertRaises(ModelCallError) as caught:
                    session.next()
            self.assertEqual(caught.exception.kind, "stream_disconnected")
            self.assertEqual(caught.exception.retry_after_seconds, expected)
            self.assertNotIn("private", caught.exception.public_message)

    def test_disconnect_cannot_turn_denial_or_unknown_error_into_busy(self):
        for event in (disconnect(401), disconnect(403), disconnect(429), disconnect(400),
                      disconnect("503"), disconnect(codexErrorInfo="sessionBudgetExceeded"),
                      disconnect(codexErrorInfo="unknown"), disconnect(codexErrorInfo=None)):
            self.failure("provider_error", START, event, completed(BUSY))
        self.failure("provider_error", START, disconnect(), disconnect(429))

    def test_subsequent_busy_error_cannot_shorten_pending_reconnect_delay(self):
        for terminal in (completed(dict(BUSY, retryAfterSeconds=1)),
                         {"method":"error", "params":dict(NOTICE, error=BUSY)}):
            with patch.object(codex.time, "monotonic_ns", return_value=10):
                error = self.failure("server_overloaded", START, disconnect(503, retry_after_seconds=310),
                                     disconnect(503, retry_after_ms=2_000), terminal)
                self.assertEqual(error.retry_after_seconds, 310)

    def test_deadline_and_empty_event_queue_are_timeout_only(self):
        session = codex.Session.__new__(codex.Session)
        session.events = Mock()
        session.events.get.side_effect = queue.Empty
        for offset in (-1, 10):
            session.deadline = time.monotonic() + offset
            with self.assertRaises(ModelCallError) as caught:
                session.next()
            self.assertEqual(caught.exception.kind, "timeout")
            self.assertIsNone(caught.exception.retry_after_seconds)

    def test_blocked_pipe_for_large_document_has_a_deadline(self):
        session = codex.Session.__new__(codex.Session)
        with subprocess.Popen([sys.executable, "-I", "-c", "import time; time.sleep(2)"],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE) as session.process:
            try:
                session.deadline = time.monotonic() + 0.1
                with self.assertRaises(ModelCallError) as caught:
                    session.send({"document":"x" * (2 * 1024 * 1024)})
                self.assertEqual(caught.exception.kind, "timeout")
            finally:
                session.close()
            self.assertIsNotNone(session.process.poll())

    def test_uncertain_shutdown_stops_retries(self):
        self.failure("provider_error", START, completed(BUSY), stops=False)
        session = codex.Session.__new__(codex.Session)
        session.process = Mock()
        session.process.poll.return_value = None
        session.process.wait.side_effect = subprocess.TimeoutExpired("codex", 3)
        with self.assertRaises(ModelCallError) as caught:
            session.close()
        self.assertEqual(caught.exception.kind, "provider_error")
        session.process.kill.assert_called_once()
