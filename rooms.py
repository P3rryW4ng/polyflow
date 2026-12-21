"""A per-job, deny-by-default private document broker."""
from copy import deepcopy
from pathlib import Path
import secrets
from common import HERE, ROLES, WorkflowError, canonical, sha
import role_strategies
from model_recovery import Recovery
from provider_common import reconnect_notice


def private_locations(config):
    locations = {(HERE / "private-roles").resolve()}
    if config.get("private_root"):
        locations.add(Path(config["private_root"]).expanduser().resolve(strict=True))
    return locations


def beneath_directory(path, directory):
    if path.is_relative_to(directory):
        return True
    return directory.exists() and any(directory.samefile(p) for p in (path, *path.parents))


def require_shared_path(path, private):
    """Require a public location, including when a case-insensitive alias names a private directory."""
    real = path.resolve(strict=True)
    reserved = {"private-roles", "role-docs", ".git", ".codex", ".claude"}
    if any(part.casefold() in reserved for part in (*path.parts, *real.parts)):
        raise WorkflowError("共享输入不得指向角色私有目录或工具配置目录。")
    for directory in private:
        if beneath_directory(real, directory):
            raise WorkflowError("共享输入不得指向角色私有目录或其中的文件。")


class Rooms:
    def __init__(self, repo, role_map, private_root=None, *, meter=None, scope=None):
        self.role_map=role_map
        self.strategies = {
            role: role_strategies.resolve(role, settings.get("strategy", role_strategies.DEFAULT))
            for role, settings in self.role_map.items()
        }
        self.meter=meter
        self.review_rework=False
        self.rework_reason=None
        self.calls=[]
        self.notes={}
        self.scope=scope
        self.foreign_markers=()
        repo = Path(repo).resolve(strict=True)
        folder=Path(private_root or HERE/"private-roles").expanduser().resolve(strict=True)
        if beneath_directory(folder, repo) or beneath_directory(repo, folder):
            raise WorkflowError("业务仓库与角色私有目录必须独立。")
        for role in ROLES:
            path=folder/(role+".md")
            if path.resolve(strict=True)!=path or path.stat().st_nlink!=1 or path.stat().st_size>32768:
                raise WorkflowError("角色笔记必须是独立的普通小文件。")
            body=path.read_text(encoding="utf-8").strip()
            if len(body)<12 or any(n["text"]==body for n in self.notes.values()):
                raise WorkflowError("角色笔记为空、过短或与其他角色重复。")
            self.notes[role]={"text":body,"marker":secrets.token_hex(24)}
        self.audit=[]
        for reader in ROLES:
            for owner in ROLES:
                try:
                    self.read_note(reader,owner); allowed=True
                except PermissionError:
                    allowed=False
                if allowed!=(reader==owner): raise WorkflowError("私有笔记隔离自检未通过。")
                self.audit.append({"reader":reader,"owner":owner,"allowed":allowed})

    def read_note(self,reader,owner):
        if reader!=owner or reader not in self.notes: raise PermissionError("跨角色读取被拒绝。")
        return deepcopy(self.notes[owner])

    def check(self, obj, allow=None):
        serialized=canonical(obj)
        if any(marker.encode() in serialized for marker in self.foreign_markers):
            raise WorkflowError("拦截了包含同工单其他上下文私有标记的投递或交付物。")
        for role,n in self.notes.items():
            if role!=allow and any(canonical(s)[1:-1] in serialized for s in n.values()):
                raise WorkflowError("拦截了包含其他角色私有标记或整段笔记的投递或交付物。")

    def call(self,role,docs,schema):
        self.check(docs)
        if role not in self.strategies:
            raise WorkflowError("未配置此岗位。")
        strategy = self.strategies[role]
        backend=self.role_map[role]["backend"]; model=self.role_map[role]["model"]
        attempt={"role":role,"strategy":strategy.id,"backend":backend,"requested_model":model,
                 "inputs":[],"foreign_markers":0}
        note = self.read_note(role,role)
        if self.scope is not None:
            attempt["private_marker_sha256"] = sha(note["marker"].encode())
        self.calls.append(attempt)
        field = next((name for name in ("reason", "decision") if name in schema["required"]), "")
        try:
            guidance = strategy.guidance(field)
            if not isinstance(guidance, str):
                raise WorkflowError("岗位策略须返回文本。")
            payload = dict(docs)
            if guidance:
                self.check(guidance)
                payload["role_contract"] = (payload.get("role_contract", "") + "\n" + guidance).strip()
        except Exception:
            attempt["failure_kind"] = "strategy_error"
            raise WorkflowError(f"{role} 岗位策略 {strategy.id} 执行失败。") from None
        payload["private_note"] = note
        self.check(payload,allow=role)
        attempt["inputs"] = sorted(payload)
        rework = self.rework_reason
        if self.review_rework:
            rework = "review_rework"
        elif role == "coordinator" and "format_feedback" in docs:
            rework = "contract_retry"
        return self._dispatch(role, payload, schema, attempt, rework)

    def _dispatch(self, role, payload, schema, attempt, rework):
        from providers import call_role, check_shape
        recovery = Recovery(self.role_map[role])
        while True:
            if recovery.current:
                attempt = {k:v for k,v in attempt.items()
                           if k not in ("attempt", "failure_kind", "failure_reason")}
                attempt["requested_model"] = recovery.model
                attempt["technical_retry"] = True
                self.calls.append(attempt)
            row = self.meter.begin(role, rework, scope=self.scope, recovery=recovery.current, model=recovery.model) if self.meter else None
            if self.scope is not None and row is not None:
                attempt["attempt"] = row["attempt"]
            receipt = None
            try:
                # A retry gets exactly this call's frozen inputs, never a previous model's output.
                signal = reconnect_notice.set((lambda: self.meter.reconnect(row)) if self.meter else None)
                try:
                    result, receipt = call_role(recovery.backend, recovery.model, role, deepcopy(payload), deepcopy(schema))
                finally:
                    reconnect_notice.reset(signal)
                self.check([result, receipt])
                required = set(schema["required"])
                if role == "reviewer" and "read_more" in required and isinstance(result, dict) and set(result) == required - {"read_more"}:
                    direct = {**result, "read_more": []}
                    if check_shape(schema, direct):
                        result = direct
                if not isinstance(result,dict) or set(result)!=required:
                    raise WorkflowError("角色交付字段与约定不一致。")
                attempt["receipt"] = receipt
            except Exception as exc:
                invalid = receipt is not None or getattr(exc, "kind", None) == "invalid_delivery"
                attempt["failure_kind"] = "invalid_delivery" if invalid else "provider_error"
                event = recovery.failed(exc)
                if event and event.get("stop") != "non_retryable":
                    attempt["failure_reason"] = event["reason"]
                if self.meter:
                    usage = receipt.get("usage") if receipt is not None else getattr(exc, "usage", None)
                    self.meter.end(row, usage, attempt["failure_kind"], recovery=event)
                if not event or event["phase"] != "waiting":
                    raise
                recovery.wait(event)
                continue
            if self.meter:
                self.meter.end(row, receipt.get("usage"), "succeeded")
            return result
