"""Isolated stdio Codex app-server transport. Does not load workspace files."""
import json
import math
import os
import queue
import re
import selectors
import shutil
import subprocess
import tempfile
import threading
import time

from common import utc_now
from provider_common import ModelCallError, reconnect_notice, token_count


# Codex checks the decoded turn/start text, not its UTF-8 wire size or token count.
MAX_INPUT_CHARS = 1_048_576
SETUP_TIMEOUT_SECONDS = 150
TURN_IDLE_SECONDS = 150
TURN_TOTAL_SECONDS = 900
OUTPUT_DELTAS = {"item/agentMessage/delta", "item/reasoning/summaryTextDelta", "item/reasoning/textDelta"}


class _TurnTimer:
    """Keep only timings and counts. A configured fixed deadline retains its original semantics."""
    def __init__(self, override):
        self.idle = TURN_IDLE_SECONDS if override is None else None
        self.total = TURN_TOTAL_SECONDS if override is None else override
        self.started = self.last = time.monotonic()
        self.limit = self.started + self.total
        self.count = 0
        self.max_gap = 0

    @property
    def deadline(self):
        return self.limit if self.idle is None else min(self.limit, self.last + self.idle)

    def progress(self, now):
        self.max_gap = max(self.max_gap, now - self.last)
        self.last = now
        self.count += 1

    def receipt(self, now):
        return {"idle_timeout_seconds": self.idle, "total_timeout_seconds": self.total,
                "elapsed_ms": round((now - self.started) * 1000), "progress_events": self.count,
                "last_progress_ms": round((self.last - self.started) * 1000) if self.count else None,
                "max_idle_ms": round(max(self.max_gap, now - self.last) * 1000)}


def _input_stage(role, documents):
    # Only publish fixed labels. Document names and contents may be private.
    if role == "coordinator" and any(key in documents for key in (
            "gradle_module_candidates", "gradle_module_catalog", "gradle_module_proofs")):
        return "协调者（Android 模块发现）"
    if role == "coordinator" and "proposed_contract" in documents:
        return "协调者（验收条件核对）"
    return {"coordinator": "协调者", "developer": "开发者", "tester": "测试者",
            "reviewer": "评审者"}.get(role, "岗位")


def _limit_error(stage, length, limit, *, local):
    action = "已在本地拦截，未启动模型。" if local else "Codex 已拒绝 turn/start。"
    return ModelCallError(
        f"{stage}的 Codex 输入超限。实际 {length} 个字符，上限 {limit} 个字符。"
        f"{action}请缩小单次读取范围，按模块或文件分批提供材料后重试。",
        kind="input_too_large",
        usage={"input_tokens": 0, "output_tokens": 0, "total_tokens": 0} if local else None)


def _check_input(stage, text):
    if len(text) > MAX_INPUT_CHARS:
        raise _limit_error(stage, len(text), MAX_INPUT_CHARS, local=True)


class _RoleInput:
    """Serialize once before starting the CLI. Hand the checked text to every attempt."""
    def __init__(self, role, payload):
        self.stage = _input_stage(role, payload["documents"])
        self.text = json.dumps(payload, ensure_ascii=False)
        _check_input(self.stage, self.text)
        self.document_names = sorted(payload["documents"])


DISABLED_FEATURES = (
    "apps", "browser_use", "computer_use", "goals", "hooks", "image_generation",
    "memories", "multi_agent", "plugins", "shell_tool", "skill_search",
    "tool_suggest", "unified_exec", "view_image", "workspace_dependencies",
)


class InheritedServers(ModelCallError):
    def __init__(self, names):
        super().__init__("角色线程发现继承的 MCP 服务，未发送角色材料。")
        self.names = names


def _denied(error):
    # A client retry flag alone must never bypass auth, quota or rate limiting.
    info = error.get("codexErrorInfo")
    if info in ("unauthorized", "usageLimitExceeded", "rateLimitExceeded", "sessionBudgetExceeded"):
        return True
    # Connection errors carry the HTTP status inside a tagged enum.
    nested = [obj for obj in info.values() if isinstance(obj, dict)] if isinstance(info, dict) else []
    return any(obj.get(key) in (401, 403, 429) for obj in (error, *nested)
               for key in ("code", "httpStatusCode"))


def _overload(error, *envelopes, rpc=False):
    """Only trust protocol codes. Messages and additionalDetails can contain user data."""
    if not isinstance(error, dict):
        return None
    data = error.get("data") if rpc else None
    fields = (data, error) if isinstance(data, dict) else (error,)
    if any(_denied(obj) for obj in (*fields, *envelopes)):
        return None
    info = next((obj["codexErrorInfo"] for obj in fields if obj.get("codexErrorInfo") is not None), None)
    if info is None and rpc:
        # Codex app-server's request queue reports overload as JSON-RPC -32001.
        info = next((obj["code"] for obj in fields if "code" in obj), None)
        if info == -32001:
            info = "serverOverloaded"
    if info not in ("serverOverloaded", "server_overloaded"):
        return None
    return ModelCallError("Codex 服务器繁忙。", kind="server_overloaded",
                          retry_after_seconds=_retry_delay(*fields, *envelopes))


def _retry_delay(*fields):
    # v2 TurnError need not carry an interval. Never guess units from prose.
    hints = []
    for obj in fields:
        for key, scale in (("retryAfterSeconds", 1), ("retry_after_seconds", 1),
                           ("retryAfterMs", 1000), ("retry_after_ms", 1000)):
            value = obj.get(key)
            if type(value) is int and value >= 0:
                hints.append((value + scale - 1) // scale)
            elif type(value) is float and math.isfinite(value) and value >= 0:
                hints.append(math.ceil(value / scale))
    return max(hints, default=None)


def _disconnect(error):
    """0.167.1 loses upstream details in some SSE retry notices. Do not infer overload."""
    info = error.get("codexErrorInfo")
    if _denied(error) or not isinstance(info, dict) or set(info) != {"responseStreamDisconnected"}:
        return False
    detail = info["responseStreamDisconnected"]
    if not isinstance(detail, dict) or "httpStatusCode" not in detail:
        return False
    status = detail["httpStatusCode"]
    return status is None or (type(status) is int and status in (502, 503, 504))


def _terminal_failure(error, *fields):
    if any(_denied(obj) for obj in fields):
        return None
    busy = _overload(error, *fields)
    if busy is not None:
        return busy
    if isinstance(error, dict) and _disconnect(error):
        detail = error["codexErrorInfo"]["responseStreamDisconnected"]
        return ModelCallError("Codex 响应流中断，本次连接已结束。", kind="stream_disconnected",
                              retry_after_seconds=_retry_delay(error, detail, *fields))
    return None


def server_setting(name):
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", name):
        raise ModelCallError("发现无法安全逐项禁用的 MCP 服务名称。")
    return "mcp_servers." + name + ".enabled"


def token_usage(total):
    inputs = token_count(total, "inputTokens")
    outputs = token_count(total, "outputTokens")
    tokens = token_count(total, "totalTokens")
    if None in (inputs, outputs, tokens):
        return None
    return {"input_tokens": inputs, "output_tokens": outputs, "total_tokens": tokens,
            "cached_input_tokens": token_count(total, "cachedInputTokens"),
            "cache_write_input_tokens": token_count(total, "cacheWriteInputTokens"),
            "reasoning_output_tokens": token_count(total, "reasoningOutputTokens")}


def command(binary, disabled_servers=()):
    args = [binary, "app-server", "--listen", "stdio://"]
    for flag in DISABLED_FEATURES:
        args.extend(["--disable", flag])
    for setting in ("agents.enabled=false",
                    "skills.include_instructions=false", 'web_search="disabled"',
                    "project_doc_max_bytes=0"):
        args.extend(["-c", setting])
    # Nested settings merge with the actual transport definition. Clearing the
    # whole mcp_servers map does not clear servers from lower config layers.
    for name in sorted(disabled_servers):
        args.extend(["-c", server_setting(name) + "=false"])
    return args


class Session:
    reconnecting = None
    final_envelope = None
    input_stage = "岗位"
    turn_timer = None

    def __init__(self, cwd, disabled_servers=()):
        explicit = os.environ.get("ROLE_CODEX_BIN")
        if explicit and not os.path.isabs(explicit):
            raise ModelCallError("ROLE_CODEX_BIN 必须是 Codex CLI 的绝对路径。")
        binary = explicit or shutil.which("codex")
        if not binary or not os.path.isfile(binary) or not os.access(binary, os.X_OK):
            raise ModelCallError("本机找不到 Codex CLI。")
        self.disabled_servers = disabled_servers
        self.process = subprocess.Popen(command(binary, disabled_servers), cwd=cwd, stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self.events = queue.Queue()
        self.deadline = time.monotonic() + SETUP_TIMEOUT_SECONDS
        self.seq = 0
        self.message = None
        self.finished = None
        self.early_error = None
        self.turn_id = None
        self.thread_id = None
        self.usage_turn_id = None
        self.usage = None
        def collect():
            try:
                while True:
                    line = self.process.stdout.readline(2 * 1024 * 1024)
                    if not line or not line.endswith(b"\n"):
                        break
                    self.events.put(json.loads(line))
            except (OSError, ValueError):
                pass
            finally:
                self.events.put(None)
        threading.Thread(target=collect, daemon=True).start()

    def close(self):
        # execute() must reap the old app-server before exposing a retryable failure.
        try:
            if self.process.poll() is None:
                self.process.terminate()
                try:
                    self.process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    self.process.wait(timeout=3)
            if self.process.poll() is None:
                raise ModelCallError("无法确认 Codex app-server 已退出，停止重试。")
            self.process.stdin.close()
            self.process.stdout.close()
        except (OSError, subprocess.SubprocessError):
            raise ModelCallError("无法确认 Codex app-server 已退出，停止重试。") from None

    def send(self, message):
        # Large attachments can fill the pipe before next() gets to check the deadline.
        deadline = self.turn_timer.deadline if self.turn_timer else self.deadline
        data = memoryview((json.dumps(message, ensure_ascii=False) + "\n").encode())
        fd = self.process.stdin.fileno()
        os.set_blocking(fd, False)
        with selectors.DefaultSelector() as ready:
            ready.register(fd, selectors.EVENT_WRITE)
            while data:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not ready.select(remaining) or time.monotonic() >= deadline:
                    raise ModelCallError("Codex app-server 发送超时。", kind="timeout")
                try:
                    sent = os.write(fd, data)
                except BlockingIOError:
                    continue
                if not sent:
                    raise ModelCallError("Codex app-server 输入管道已关闭。")
                data = data[sent:]

    def _notify_reconnect(self):
        tid, _ = self.reconnecting
        if self.turn_id != tid:
            raise ModelCallError("Codex 重连事件未通过回合核对。")
        notify = reconnect_notice.get()
        if notify is not None:
            notify()

    def _respect_reconnect_delay(self, failure):
        if self.reconnecting is None:
            return failure
        tid, until = self.reconnecting
        if tid != self.turn_id:
            return ModelCallError("Codex 重连事件未通过回合核对。")
        remaining = until - time.monotonic_ns()
        if remaining > 0:
            failure.retry_after_seconds = max(failure.retry_after_seconds or 0,
                                              (remaining + 999_999_999) // 1_000_000_000)
        return failure

    def _wait_error(self):
        timer = self.turn_timer
        if timer is None:
            detail = "app-server 等待超时"
        elif timer.deadline == timer.limit:
            detail = f"模型回合总时限已到（{timer.total} 秒）"
        else:
            detail = f"模型回合空闲超时（{timer.idle} 秒未收到有效输出）"
        if self.reconnecting is not None:
            return self._respect_reconnect_delay(ModelCallError(
                f"Codex 响应流中断，等待重连超时。{detail}。", kind="stream_disconnected"))
        return ModelCallError(f"Codex {detail}。", kind="timeout")

    def _handle_error(self, params):
        tid = params.get("turnId")
        error = params.get("error")
        if (not self.thread_id or params.get("threadId") != self.thread_id
                or not isinstance(tid, str) or not tid or self.turn_id not in (None, tid)
                or type(params.get("willRetry")) is not bool or not isinstance(error, dict)):
            raise ModelCallError("Codex 错误事件未通过回合核对。")
        # Events may race the turn/start reply. Validate identities before publication.
        if _denied(params):
            raise ModelCallError("Codex 拒绝调用，请检查当前登录、额度与权限。")
        failure = _overload(error, params) if params["willRetry"] else _terminal_failure(error, params)
        if failure:
            if self.turn_id is not None:
                raise self._respect_reconnect_delay(failure)
            self.early_error = (tid, failure)
            return
        if not params["willRetry"] or not _disconnect(error):
            raise ModelCallError("Codex 模型回合失败，请检查当前登录、网络和模型可用性。")
        # A reconnect notice never buys more time for this turn.
        previous_tid, until = self.reconnecting or (tid, 0)
        if previous_tid != tid:
            raise ModelCallError("Codex 重连事件未通过回合核对。")
        delay = _retry_delay(error, params, error["codexErrorInfo"]["responseStreamDisconnected"])
        if delay:
            until = max(until, time.monotonic_ns() + delay * 1_000_000_000)
        self.reconnecting = (tid, until)
        if self.turn_id is not None:
            self._notify_reconnect()

    def next(self):
        deadline = self.turn_timer.deadline if self.turn_timer else self.deadline
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise self._wait_error()
        try:
            msg = self.events.get(timeout=remaining)
        except queue.Empty:
            raise self._wait_error() from None
        # A queued event can win the wake-up race at or after either deadline.
        now = time.monotonic()
        if now >= deadline:
            raise self._wait_error()
        if not isinstance(msg, dict):
            raise ModelCallError("Codex app-server 已结束或协议异常。")
        method = msg.get("method")
        if method and "id" in msg:
            raise ModelCallError("Codex 请求额外的客户端能力，本角色无此权限。")
        params = msg.get("params", {})
        if not isinstance(params, dict):
            raise ModelCallError("Codex 事件参数无效。")
        if method and self.thread_id and params.get("threadId") not in (None, self.thread_id):
            raise ModelCallError("Codex 返回了其他线程的事件。")
        if method == "error":
            self._handle_error(params)
        if (method in OUTPUT_DELTAS and self.turn_timer and self.turn_id and self.finished is None
                and params.get("threadId") == self.thread_id and params.get("turnId") == self.turn_id
                and "error" not in msg and "error" not in params
                and isinstance(params.get("delta"), str) and params["delta"].strip()):
            self.turn_timer.progress(now)
        if method in {"item/started", "item/completed"}:
            item = params.get("item", {})
            kind = item.get("type")
            if kind not in {"userMessage", "agentMessage", "reasoning"}:
                # Expose a protocol category, never the tool arguments, output or role documents.
                label = kind if kind in {"commandExecution", "fileChange", "mcpToolCall", "dynamicToolCall",
                                         "webSearch", "plan", "contextCompaction"} else "其他事件"
                raise ModelCallError(f"Codex 角色产生了本岗位未开放的事件（{label}），已拒绝交付。")
            if method == "item/completed" and kind == "agentMessage" and item.get("phase") != "commentary":
                self.message = item.get("text")
        if method == "model/rerouted":
            raise ModelCallError("Codex 报告模型路由发生了变化。")
        if method == "thread/tokenUsage/updated" and self.thread_id and params.get("threadId") == self.thread_id:
            tid = params.get("turnId")
            if isinstance(tid, str) and tid and self.turn_id in (None, tid):
                # One fresh ephemeral thread per role call. The total already includes
                # all model requests in this turn; successive notifications overwrite it.
                counters = params.get("tokenUsage")
                self.usage_turn_id = tid
                self.usage = token_usage(counters.get("total") if isinstance(counters, dict) else None)
        if method in {"turn/completed", "turn/failed"}:
            if not self.thread_id or params.get("threadId") != self.thread_id:
                raise ModelCallError("Codex 回合结束事件未通过线程核对。")
            turn = params.get("turn", {})
            if not isinstance(turn, dict):
                raise ModelCallError("Codex 回合结束事件无效。")
            self.final_envelope = params
            if method == "turn/failed":
                turn = {"status": "failed", "id": turn.get("id", params.get("turnId")),
                        "error": turn.get("error", params.get("error"))}
            self.finished = turn
        return msg

    def observed_usage(self):
        if self.usage is None or self.usage_turn_id != self.turn_id:
            return None
        if not self.finished or self.finished.get("id") != self.turn_id:
            return {**self.usage, "complete": False}
        return self.usage

    def rpc(self, method, params):
        if method == "turn/start":
            text = params["input"][0]["text"]
            _check_input(self.input_stage, text)
        self.seq += 1
        self.send({"id": self.seq, "method": method, "params": params})
        while True:
            msg = self.next()
            if msg.get("id") != self.seq:
                continue
            if "error" in msg:
                error = msg["error"]
                # An installed CLI may enforce a smaller limit. Never echo its raw message.
                if method == "turn/start" and isinstance(error, dict) and error.get("code") == -32602:
                    message = error.get("message")
                    limit = isinstance(message, str) and re.fullmatch(
                        r"Input exceeds the maximum length of ([1-9][0-9]{0,8}) characters\.", message)
                    if limit:
                        raise _limit_error(self.input_stage, len(text), int(limit[1]), local=False)
                failure = _overload(error, rpc=True)
                if failure:
                    raise self._respect_reconnect_delay(failure)
                raise ModelCallError(f"Codex 拒绝了 {method} 请求，未能识别具体原因。")
            return msg.get("result") or {}

    def run(self, cwd, role, model, payload, schema, instructions, turn_timeout=None):
        if not isinstance(payload, _RoleInput):
            payload = _RoleInput(role, payload)
        self.input_stage = payload.stage
        self.rpc("initialize", {
            "clientInfo": {"name": "polyflow", "version": "1"},
            "capabilities": {"experimentalApi": True}})
        self.send({"method": "initialized"})
        info = self.rpc("thread/start", {
            "model": model, "modelProvider": "openai", "allowProviderModelFallback": False,
            "cwd": cwd, "sandbox": "read-only", "approvalPolicy": "never",
            "ephemeral": True, "environments": [], "selectedCapabilityRoots": [],
            "runtimeWorkspaceRoots": [], "dynamicTools": [],
            "config": {server_setting(name): False for name in self.disabled_servers},
            "developerInstructions": instructions})
        if (info.get("model") != model or info.get("modelProvider") != "openai"
                or info.get("instructionSources") != []
                or info.get("approvalPolicy") != "never"
                or info.get("thread", {}).get("ephemeral") is not True):
            raise ModelCallError("Codex 线程的模型、临时状态、审批策略或指令来源未通过检查。")
        self.thread_id = info["thread"]["id"]
        if not isinstance(self.thread_id, str) or not self.thread_id:
            raise ModelCallError("Codex 未返回有效线程编号。")
        names = set()
        params = {"threadId": self.thread_id, "limit": 100}
        while True:
            page = self.rpc("mcpServerStatus/list", params)
            if not isinstance(page.get("data"), list):
                raise ModelCallError("没有取得角色线程的完整 MCP 清单。")
            for server in page["data"]:
                name = server.get("name")
                server_setting(name)
                if not (server.get("runtimeStatus") == "disabled" and server.get("tools") == {}
                        and server.get("resources") == [] and server.get("resourceTemplates") == []):
                    names.add(name)
            if not page.get("nextCursor"):
                break
            params["cursor"] = page["nextCursor"]
        if names:
            raise InheritedServers(names)
        effort = os.environ.get("POLYFLOW_CODEX_REASONING_EFFORT")
        if effort is not None and effort not in {"minimal", "low", "medium", "high", "xhigh"}:
            raise ModelCallError("POLYFLOW_CODEX_REASONING_EFFORT 的设置无效。")
        turn_started_at = utc_now()
        self.turn_timer = _TurnTimer(turn_timeout)
        start = self.rpc("turn/start", {
            "threadId": self.thread_id, "model": model, "environments": [],
            "input": [{"type": "text", "text": payload.text}],
            "outputSchema": schema, **({"effort": effort} if effort is not None else {})})
        self.turn_id = start["turn"]["id"]
        if not isinstance(self.turn_id, str) or not self.turn_id:
            raise ModelCallError("Codex 未返回有效回合编号。")
        if self.reconnecting is not None:
            self._notify_reconnect()
        if self.early_error:
            tid, failure = self.early_error
            if tid != self.turn_id:
                raise ModelCallError("Codex 错误事件未通过回合核对。")
            raise self._respect_reconnect_delay(failure)
        if start["turn"].get("status") == "failed":
            self.finished = start["turn"]
        while self.finished is None:
            self.next()
        timing = self.turn_timer.receipt(time.monotonic())
        turn_ended_at = utc_now()
        if self.finished.get("id") == self.turn_id and self.finished.get("status") == "failed":
            failure = _terminal_failure(self.finished.get("error"), self.finished, self.final_envelope or {})
            if failure:
                raise self._respect_reconnect_delay(failure)
        if self.finished.get("id") != self.turn_id or self.finished.get("status") != "completed":
            raise ModelCallError("Codex 模型回合未完成，请检查当前登录、网络和模型可用性。")
        try:
            value = json.loads(self.message)
        except (TypeError, ValueError):
            raise ModelCallError("Codex 未返回有效的角色 JSON。", kind="invalid_delivery") from None
        if not isinstance(value, dict):
            raise ModelCallError("Codex 角色交付物必须是 JSON 对象。", kind="invalid_delivery")
        receipt = {
            "role": role, "model": info["model"], "backend": "codex",
            "thread_id": self.thread_id, "turn_id": self.turn_id, "response_id": self.turn_id,
            "model_source": "thread/start.model", "environment_access": False,
            "usage": self.observed_usage(),
            "reachable_mcp_services": 0, "input_documents": payload.document_names, "input_chars": len(payload.text),
            "turn_started_at": turn_started_at, "turn_ended_at": turn_ended_at,
            "turn_timing": timing,
            "reasoning_effort": effort if effort is not None else info.get("reasoningEffort"),
            "reasoning_effort_source": ("environment" if effort is not None else
                                        "thread/start.reasoningEffort" if info.get("reasoningEffort") else None),
        }
        return value, receipt



def catalog(cwd):
    session = Session(cwd)
    session.deadline = time.monotonic() + 18
    try:
        session.rpc("initialize", {"clientInfo": {"name": "polyflow_catalog", "version": "1"},
                                   "capabilities": {"experimentalApi": True}})
        session.send({"method": "initialized"})
        result = []
        params = {"limit": 100, "includeHidden": False}
        seen = set()
        while True:
            page = session.rpc("model/list", params)
            if not isinstance(page.get("data"), list):
                raise ModelCallError("Codex 模型目录协议不匹配。")
            for item in page["data"]:
                model = item.get("model")
                if model and re.fullmatch(r"[a-zA-Z0-9_.:-]{1,128}", model):
                    result.append({"id": model, "kind": "model", "aliases": [], "default": item.get("isDefault") is True,
                                   "availability": "unverified"})
            cursor = page.get("nextCursor")
            if not cursor:
                return result
            if cursor in seen or len(seen) >= 30:
                raise ModelCallError("Codex 模型目录分页异常。")
            seen.add(cursor)
            params["cursor"] = cursor
    finally:
        session.close()


def execute(cwd, model, role, documents, schema, instructions):
    setting = os.environ.get("POLYFLOW_CODEX_TURN_TIMEOUT_SECONDS")
    turn_timeout = None
    if setting is not None:
        if (not setting.isascii() or not setting.isdecimal() or len(setting) > 3
                or not 1 <= int(setting) <= TURN_TOTAL_SECONDS):
            raise ModelCallError("POLYFLOW_CODEX_TURN_TIMEOUT_SECONDS 须为 1 至 900 的整数。")
        turn_timeout = int(setting)
    payload = _RoleInput(role, {"role": role, "documents": documents})
    disabled = set()
    for attempt in range(2):
        session = Session(cwd, disabled)
        try:
            return session.run(cwd, role, model, payload, schema, instructions, turn_timeout)
        except InheritedServers as error:
            if attempt:
                raise
            disabled = error.names
        except ModelCallError as error:
            error.usage = session.observed_usage()
            raise
        except (subprocess.SubprocessError, KeyError, TypeError, ValueError, OSError):
            raise ModelCallError("Codex 角色调用失败或协议不匹配。", usage=session.observed_usage()) from None
        finally:
            session.close()
