"""Provider discovery is metadata-only. A verified model turn has a separate receipt."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
import re
import shutil
import subprocess
import tempfile

import provider_claude as claude
import provider_codex as codex
from provider_common import ModelCallError


INSTRUCTIONS = {
    "coordinator": "将需求来源整理为一致的验收合同。保留原文含义，标明每一术语、验收项的原始引用。无法判定的矛盾或歧义填入 questions。",
    "developer": "根据需求和验收标准实现最小的完整功能。只在允许的生产目录新增或替换文件，交付完整内容和仓库相对路径。保留原有公开接口和非目标行为。",
    "tester": "独立依据需求、公开接口和既有测试契约编写可实际执行的测试。只交付获准测试范围内的完整文件、覆盖的验收项和所需运行信息。",
    "reviewer": "逐项对照需求和质量规则阅读实际 diff 及版本绑定的测试证据；只给有证据的评审结论。审核结论绑定到候选变更和证据的原始标识。",
}
SOURCES = {"codex": "Codex app-server model/list", "claude": "Claude Code SDK initialize.models (value/resolvedModel)"}
MODEL_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,127}\Z")


def binary(backend):
    override = os.environ.get("ROLE_" + backend.upper() + "_BIN")
    path = override if override else shutil.which(backend)
    if not path or not os.path.isabs(path) or not os.path.isfile(path) or not os.access(path, os.X_OK):
        return None
    return path


def discover_one(backend):
    exe = binary(backend)
    row = {"installed": bool(exe), "version": None, "auth_status": "unknown", "isolated_auth_status": "unknown",
           "catalog_source": SOURCES[backend], "catalog_status": "unavailable", "models": [],
           "isolation_status": "unavailable"}
    if not exe:
        return row
    with tempfile.TemporaryDirectory(prefix="polyflow-catalog-") as cwd:
        try:
            info = subprocess.run([exe, "--version"], cwd=cwd, capture_output=True, text=True, timeout=10)
            version = re.search(r"\b\d+\.\d+\.\d+(?:[-+][A-Za-z0-9.-]+)?", info.stdout)
            row["version"] = version[0] if version else None
            if backend == "codex":
                status = subprocess.run([exe, "login", "status"], cwd=cwd, capture_output=True, timeout=12)
                if status.returncode == 0:
                    row["auth_status"] = "signed_in"
                elif status.returncode == 1 and b"not logged in" in (status.stdout + status.stderr).lower():
                    row["auth_status"] = "signed_out"
                row["isolated_auth_status"] = row["auth_status"]
                rows = codex.catalog(cwd)
                row["isolation_status"] = "checked_on_call"
            else:
                row["auth_status"] = claude.auth(exe, cwd, isolated=False)
                row["isolated_auth_status"] = claude.auth(exe, cwd, isolated=True)
                rows = claude.catalog(exe, cwd)
                row["isolation_status"] = "checked"
            row.update(models=rows, catalog_status="ok")
        except (ModelCallError, subprocess.SubprocessError, KeyError, TypeError, ValueError, OSError):
            # Never return arbitrary command output, user settings, or account details.
            row["error"] = "模型目录或隔离能力未能通过当前 CLI 检查。"
    return row


def list_providers():
    with ThreadPoolExecutor(max_workers=len(SOURCES)) as pool:
        discoveries = pool.map(discover_one, SOURCES)
        return dict(zip(SOURCES, discoveries))


def check_shape(schema, value):
    kind = schema.get("type")
    if kind == "object":
        properties = schema.get("properties", {})
        valid = (isinstance(value, dict) and schema.get("additionalProperties") is False
                 and set(schema.get("required", [])) <= value.keys() <= properties.keys()
                 and all(check_shape(properties[name], child) for name, child in value.items()))
    elif kind == "array":
        valid = isinstance(value, list) and all(check_shape(schema["items"], child) for child in value)
    elif kind == "boolean":
        valid = type(value) is bool
    elif kind == "integer":
        valid = type(value) is int
    elif kind == "number":
        valid = type(value) in (int, float)
    elif kind == "string":
        valid = isinstance(value, str)
    elif kind == "null":
        valid = value is None
    else:
        return False
    return valid and ("enum" not in schema or value in schema["enum"])


def call_role(backend, model, role, documents, schema):
    if (backend not in SOURCES or role not in INSTRUCTIONS or not isinstance(model, str) or not MODEL_ID.fullmatch(model)
            or not isinstance(documents, dict) or not isinstance(schema, dict) or schema.get("type") != "object"
            or schema.get("additionalProperties") is not False or not isinstance(schema.get("properties"), dict)):
        raise ModelCallError("角色、后端、模型、上下文或交付 schema 无效。")
    try:
        json.dumps([documents, schema], allow_nan=False)
    except (ValueError, TypeError):
        raise ModelCallError("角色上下文和交付 schema 必须可编码成 JSON。") from None
    path = binary(backend)
    if not path:
        raise ModelCallError("本机找不到所选后端的 CLI。")
    instructions = (INSTRUCTIONS[role] + "只读本次投递的文档。role_contract 如存在，说明本角色的交付细节。"
                    "私有笔记和标记须留在角色内部。遵循项目标准和返回 schema。")
    try:
        with tempfile.TemporaryDirectory(prefix="polyflow-role-") as directory:
            cwd = os.path.realpath(directory)
            if backend == "codex":
                result, receipt = codex.execute(cwd, model, role, documents, schema, instructions)
            else:
                result, receipt = claude.execute(path, cwd, model, role, documents, schema, instructions)
        if not check_shape(schema, result):
            raise ModelCallError("模型实际交付字段和类型与角色 schema 不符。",
                                 kind="invalid_delivery", usage=receipt.get("usage"))
        return result, receipt
    except (subprocess.SubprocessError, KeyError, TypeError, ValueError, OSError):
        raise ModelCallError("所选模型调用失败或协议不匹配，请核对后端版本与隔离身份。") from None
