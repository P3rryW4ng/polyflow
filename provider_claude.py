"""Claude Code's stream-JSON control protocol; no application access to credentials."""
import json
import os
from pathlib import Path
import re
import selectors
import shutil
import subprocess
import time
import uuid

from provider_common import ModelCallError, token_count


MODEL = re.compile(r"claude-[a-z0-9][a-z0-9.-]*-[0-9][a-z0-9.-]*\Z")
EMPTY_MCP = '{"mcpServers":{}}'
# Keep the CLI's own Anthropic API authentication. Strip inherited hooks, alternate
# endpoints, node preloads, plugins, tool injectors, and third-party credentials.
# env(1) inherits the permitted variables; Python need not access their values.
PRESERVED = {"PATH", "HOME", "USER", "LANG", "LC_ALL", "TMPDIR", "TMP", "TEMP", "SystemRoot",
             "SSL_CERT_FILE", "SSL_CERT_DIR", "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "ANTHROPIC_API_KEY"}


def isolated_command(binary, cwd, *args):
    env_bin = shutil.which("env", path=os.defpath)
    if not env_bin:
        raise ModelCallError("该主机缺少用于隔离 Claude 环境的 env 程序。")
    command = [env_bin]
    for name in os.environ.keys() - PRESERVED:
        command.extend(["-u", name])
    command.extend(["CLAUDE_CONFIG_DIR=" + str(Path(cwd) / "config"),
                    "CLAUDE_CODE_DISABLE_CLAUDE_MDS=1", "CLAUDE_CODE_DISABLE_AUTO_MEMORY=1",
                    "CLAUDE_AGENT_SDK_DISABLE_BUILTIN_AGENTS=1", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1",
                    "DISABLE_TELEMETRY=1", "DISABLE_ERROR_REPORTING=1", binary, "--bare", "--setting-sources", "",
                    *args])
    return command


def auth(binary, cwd, *, isolated):
    args = ["auth", "status", "--json"]
    cmd = isolated_command(binary, cwd, *args) if isolated else [binary, *args]
    result = subprocess.run(cmd, cwd=cwd, capture_output=True, timeout=12)
    try:
        status = json.loads(result.stdout).get("loggedIn")
    except (ValueError, AttributeError):
        return "unknown"
    return "signed_in" if status is True else "signed_out" if status is False else "unknown"


class Stream:
    def __init__(self, binary, cwd, *, instructions, model=None, schema=None):
        flags = ["-p", "--tools", "", "--disable-slash-commands", "--strict-mcp-config",
                 "--mcp-config", EMPTY_MCP, "--no-session-persistence", "--no-chrome",
                 "--permission-mode", "dontAsk", "--input-format", "stream-json",
                 "--output-format", "stream-json", "--verbose", "--system-prompt", instructions]
        if model:
            flags += ["--model", model]
        if schema is not None:
            flags += ["--json-schema", json.dumps(schema, ensure_ascii=False)]
        self.process = subprocess.Popen(isolated_command(binary, cwd, *flags), cwd=cwd, stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0)
        self.selector = selectors.DefaultSelector()
        self.selector.register(self.process.stdout, selectors.EVENT_READ)
        self.buffer = b""
        self.deadline = time.monotonic() + (150 if model else 20)

    def close(self):
        self.selector.close()
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        self.process.stdin.close()
        self.process.stdout.close()

    def send(self, data):
        packet = (json.dumps(data, ensure_ascii=False) + "\n").encode()
        self.process.stdin.write(packet)
        self.process.stdin.flush()

    def receive(self):
        while b"\n" not in self.buffer:
            wait = self.deadline - time.monotonic()
            if wait <= 0 or not self.selector.select(wait):
                raise ModelCallError("Claude Code 等待超时。")
            packet = os.read(self.process.stdout.fileno(), 65536)
            if not packet or len(self.buffer) + len(packet) > 2 * 1024 * 1024:
                raise ModelCallError("Claude Code 返回的协议记录缺失或过大。")
            self.buffer += packet
        line, self.buffer = self.buffer.split(b"\n", 1)
        event = json.loads(line)
        if not isinstance(event, dict) or event.get("type") == "control_request":
            raise ModelCallError("Claude Code 请求了额外能力，已终止角色。")
        return event

    def control(self, subtype, **parameters):
        request = str(uuid.uuid4())
        self.send({"type": "control_request", "request_id": request,
                   "request": {"subtype": subtype, **parameters}})
        while True:
            event = self.receive()
            if event.get("type") == "system" and event.get("subtype") == "commands_changed":
                continue
            response = event.get("response", {})
            if (event.get("type") != "control_response" or response.get("request_id") != request
                    or response.get("subtype") != "success" or not isinstance(response.get("response"), dict)
                    or response.get("pending_permission_requests", []) != []):
                raise ModelCallError("Claude Code 未通过 " + subtype + " 控制协议检查。")
            return response["response"]


def model_rows(items):
    if not isinstance(items, list):
        raise ModelCallError("未获得 Claude Code 的模型目录。")
    by_id = {}
    for item in items:
        selection, resolved = item.get("value"), item.get("resolvedModel")
        if not isinstance(selection, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", selection):
            continue
        concrete = resolved if isinstance(resolved, str) and MODEL.fullmatch(resolved) else None
        if concrete is None and MODEL.fullmatch(selection):
            concrete = selection
        key = concrete or selection
        row = by_id.setdefault(key, {"id": key, "kind": "model" if concrete else "alias",
                                     "aliases": [], "default": False, "availability": "unverified"})
        if concrete and selection != concrete and selection not in row["aliases"]:
            row["aliases"].append(selection)
        row["default"] |= selection == "default"
    return list(by_id.values())


def check_preflight(session):
    init = session.control("initialize")
    if (init.get("commands") != [] or init.get("agents") != []
            or init.get("current_permission_mode") != "dontAsk"):
        raise ModelCallError("Claude 初始化发现额外命令、代理或不同权限策略。")
    if session.control("mcp_status").get("mcpServers") != []:
        raise ModelCallError("Claude 初始化发现额外 MCP 服务器。")
    usage = session.control("get_context_usage", detail="summary")
    if any(usage.get(k) != [] for k in ("memoryFiles", "mcpTools", "agents")):
        raise ModelCallError("Claude 的上下文含记忆文件、MCP 工具或其他代理。")
    if usage.get("deferredBuiltinTools", []) or usage.get("systemTools", []) and any(
            tool.get("name") != "StructuredOutput" for tool in usage["systemTools"]):
        raise ModelCallError("Claude 的上下文包含未授权工具。")
    if usage.get("skills", {}).get("includedSkills", 0) or usage.get("slashCommands", {}).get("includedCommands", 0):
        raise ModelCallError("Claude 的上下文包含技能或命令。")
    return model_rows(init.get("models")), usage.get("model")


def catalog(binary, cwd):
    session = Stream(binary, cwd, instructions="Return requested JSON.")
    try:
        models, _ = check_preflight(session)
        return models
    finally:
        session.close()


def check_system(event, model, cwd):
    if (Path(event.get("cwd", "")).resolve() != Path(cwd).resolve() or event.get("model") != model
            or event.get("permissionMode") != "dontAsk" or not event.get("session_id")
            or not isinstance(event.get("tools"), list) or set(event["tools"]) - {"StructuredOutput"}
            or any(event.get(k) != [] for k in ("mcp_servers", "slash_commands", "skills", "plugins"))):
        raise ModelCallError("Claude 实际会话的模型、目录或工具权限未通过检查。")


def token_usage(data, *, per_model=False):
    keys = (("inputTokens", "outputTokens", "cacheReadInputTokens", "cacheCreationInputTokens") if per_model
            else ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
    uncached, outputs, reads, writes = (token_count(data, name) for name in keys)
    if None in (uncached, outputs, reads, writes):
        return None
    # Anthropic reports uncached input, cache reads and cache writes separately.
    inputs = uncached + reads + writes
    return {"input_tokens": inputs, "output_tokens": outputs, "total_tokens": inputs + outputs,
            "cached_input_tokens": reads, "cache_write_input_tokens": writes, "reasoning_output_tokens": None}


def partial_usage(messages):
    if not messages:
        return None
    return {**{key: sum(row[key] for row in messages.values()) for key in
               ("input_tokens", "output_tokens", "total_tokens", "cached_input_tokens", "cache_write_input_tokens")},
            "reasoning_output_tokens": None, "complete": False}


def result_receipt(session, cwd, model, role, documents):
    messages = {}
    try:
        return read_result(session, cwd, model, role, documents, messages)
    except ModelCallError as error:
        if error.usage is None:
            error.usage = partial_usage(messages)
        raise
    except (subprocess.SubprocessError, KeyError, TypeError, ValueError, OSError):
        raise ModelCallError("Claude 角色调用失败或协议不匹配。", usage=partial_usage(messages)) from None


def read_result(session, cwd, model, role, documents, messages):
    session_id = None
    response_id = None
    while True:
        event = session.receive()
        kind = event.get("type")
        if kind == "system" and event.get("subtype") == "init":
            if session_id:
                raise ModelCallError("Claude 角色出现多余会话。")
            check_system(event, model, cwd)
            session_id = event["session_id"]
            continue
        if not session_id or event.get("session_id") != session_id:
            raise ModelCallError("Claude 返回了未绑定的会话事件。")
        if kind == "assistant":
            message = event.get("message", {})
            if message.get("model") != model or not message.get("id"):
                raise ModelCallError("Claude 实际响应模型与显式所选模型不同，或缺少响应标识。")
            observed = token_usage(message.get("usage"))
            if observed is not None:
                messages[message["id"]] = observed
            for block in message.get("content", []):
                if block.get("type") not in {"text", "thinking", "redacted_thinking", "tool_use"} or (
                        block.get("type") == "tool_use" and block.get("name") != "StructuredOutput"):
                    raise ModelCallError("Claude 尝试调用额外工具。")
            response_id = message["id"]
        elif kind == "result":
            by_model = event.get("modelUsage", {})
            if not isinstance(by_model, dict) or set(by_model) - {model}:
                raise ModelCallError("Claude 用量回执中出现了其他模型。")
            usage = token_usage(event.get("usage")) or token_usage(by_model.get(model), per_model=True) or partial_usage(messages)
            if event.get("subtype") != "success" or event.get("is_error") is not False or not response_id:
                raise ModelCallError("Claude 角色运行失败，请核对隔离身份、额度及模型权限。", usage=usage)
            value = event.get("structured_output")
            if not isinstance(value, dict):
                # Some CLI versions deliver strict JSON directly when all built-in tools are disabled.
                try:
                    value = json.loads(event.get("result", ""))
                except (ValueError, TypeError):
                    raise ModelCallError("Claude 未返回有效的角色 JSON。", kind="invalid_delivery", usage=usage) from None
            return value, {"backend": "claude", "role": role, "model": model, "response_id": response_id,
                           "thread_id": session_id, "turn_id": event.get("uuid") or response_id,
                           "model_source": "assistant.message.model", "environment_access": False,
                           "reachable_mcp_services": 0, "input_documents": sorted(documents), "usage": usage}
        elif kind not in {"rate_limit_event", "user"}:
            raise ModelCallError("Claude 返回了不在允许范围的会话事件。")


def execute(binary, cwd, model, role, documents, schema, instructions):
    if not MODEL.fullmatch(model):
        raise ModelCallError("Claude 角色必须固定到具体模型 ID，请使用目录中的 resolvedModel。")
    if auth(binary, cwd, isolated=True) != "signed_in":
        raise ModelCallError("Claude 隔离角色未登录。当前 bare 模式需由 CLI 继承 Anthropic API 身份。")
    session = Stream(binary, cwd, instructions=instructions, model=model, schema=schema)
    try:
        models, selected = check_preflight(session)
        if model not in {r["id"] for r in models if r["kind"] == "model"} or selected != model:
            raise ModelCallError("Claude 本次会话没有确认所选具体模型。")
        session.send({"type": "user", "client_composed": True, "parent_tool_use_id": None,
                      "message": {"role": "user", "content": json.dumps({"role": role, "documents": documents,
                                                                         "output_schema": schema}, ensure_ascii=False)}})
        return result_receipt(session, cwd, model, role, documents)
    finally:
        session.close()
