"""Isolated stdio Codex app-server transport. Does not load workspace files."""
import json
import os
import queue
import re
import shutil
import subprocess
import tempfile
import threading
import time

from common import utc_now
from provider_common import ModelCallError, token_count


DISABLED_FEATURES = (
    "apps", "browser_use", "computer_use", "goals", "hooks", "image_generation",
    "memories", "multi_agent", "plugins", "shell_tool", "skill_search",
    "tool_suggest", "unified_exec", "view_image", "workspace_dependencies",
)


class InheritedServers(ModelCallError):
    def __init__(self, names):
        super().__init__("角色线程发现继承的 MCP 服务，未发送角色材料。")
        self.names = names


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
        self.deadline = time.monotonic() + 150
        self.seq = 0
        self.message = None
        self.finished = None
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
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        self.process.stdin.close()
        self.process.stdout.close()

    def send(self, message):
        self.process.stdin.write((json.dumps(message, ensure_ascii=False) + "\n").encode())
        self.process.stdin.flush()

    def next(self):
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise ModelCallError("Codex app-server 等待超时。")
        try:
            msg = self.events.get(timeout=remaining)
        except queue.Empty:
            raise ModelCallError("Codex app-server 等待超时。") from None
        if not isinstance(msg, dict):
            raise ModelCallError("Codex app-server 已结束或协议异常。")
        method = msg.get("method")
        if method and "id" in msg:
            raise ModelCallError("Codex 请求额外的客户端能力，本角色无此权限。")
        params = msg.get("params", {})
        if method and self.thread_id and params.get("threadId") not in (None, self.thread_id):
            raise ModelCallError("Codex 返回了其他线程的事件。")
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
        if method == "turn/completed":
            self.finished = params.get("turn", {})
        return msg

    def observed_usage(self):
        if self.usage is None or self.usage_turn_id != self.turn_id:
            return None
        if not self.finished or self.finished.get("id") != self.turn_id:
            return {**self.usage, "complete": False}
        return self.usage

    def rpc(self, method, params):
        self.seq += 1
        self.send({"id": self.seq, "method": method, "params": params})
        while True:
            msg = self.next()
            if msg.get("id") != self.seq:
                continue
            if "error" in msg:
                raise ModelCallError(f"Codex 拒绝了 {method} 请求，请检查 CLI 版本及账户。")
            return msg.get("result") or {}

    def run(self, cwd, role, model, payload, schema, instructions, turn_timeout=None):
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
        if turn_timeout is not None:
            self.deadline = time.monotonic() + turn_timeout
        effort = os.environ.get("POLYFLOW_CODEX_REASONING_EFFORT")
        if effort is not None and effort not in {"minimal", "low", "medium", "high", "xhigh"}:
            raise ModelCallError("POLYFLOW_CODEX_REASONING_EFFORT 的设置无效。")
        start = self.rpc("turn/start", {
            "threadId": self.thread_id, "model": model, "environments": [],
            "input": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}],
            "outputSchema": schema, **({"effort": effort} if effort is not None else {})})
        turn_started_at = utc_now()
        self.turn_id = start["turn"]["id"]
        while self.finished is None:
            self.next()
        turn_ended_at = utc_now()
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
            "reachable_mcp_services": 0, "input_documents": sorted(payload["documents"]),
            "turn_started_at": turn_started_at, "turn_ended_at": turn_ended_at,
            "reasoning_effort": effort if effort is not None else info.get("reasoningEffort"),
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
        if not setting.isascii() or not setting.isdecimal() or len(setting) > 3 or not 1 <= int(setting) <= 900:
            raise ModelCallError("POLYFLOW_CODEX_TURN_TIMEOUT_SECONDS 须为 1 至 900 的整数。")
        turn_timeout = int(setting)
    disabled = set()
    for attempt in range(2):
        session = Session(cwd, disabled)
        try:
            return session.run(cwd, role, model, {"role": role, "documents": documents}, schema, instructions, turn_timeout)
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
