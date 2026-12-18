"""Pin a job's private instructions without storing their contents in job files."""
from pathlib import Path

from common import HERE, ROLES, WorkflowError, sha
from rooms import Rooms, private_locations, require_shared_path


def _identity(root, rooms):
    # Hash the exact text delivered to the model. Markers remain per context.
    return {"root": str(root), "sha256": {
        role: sha(rooms.notes[role]["text"].encode("utf-8")) for role in ROLES
    }}


def _pinned_root(config):
    pin = config["role_notes"]
    if not isinstance(pin, dict) or not isinstance(pin.get("root"), str):
        raise WorkflowError("工单缺少有效的岗位说明来源。")
    root = Path(pin["root"])
    if not root.is_absolute() or root.resolve() != root or not root.is_dir():
        raise WorkflowError("派单时的岗位说明目录已失效，请恢复原目录。")
    return root


def private_roots(config):
    private = private_locations(config)
    if "role_notes" in config:
        private.add(_pinned_root(config))
    return private


def _load(repo, config, root, **kwargs):
    try:
        for role in ROLES:
            if not (root / (role + ".md")).is_file():
                raise WorkflowError(f"缺少有效的 {role} 岗位说明。")
        return Rooms(repo, config["roles"], root, **kwargs)
    except (OSError, UnicodeError):
        raise WorkflowError("无法读取派单时的岗位说明。") from None


def capture(config):
    """Only dispatch captures new identity. A later resume must verify the original."""
    root = Path(config.get("private_root") or HERE / "private-roles").expanduser().resolve()
    private = private_locations(config) | {root}
    for key in ("workspace", "input_root", "standards", "policy_file"):
        if config.get(key):
            require_shared_path(Path(config[key]), private)
    return _identity(root, _load(config["workspace"], config, root))


def rooms_for_job(repo, config, **kwargs):
    if "role_notes" not in config:  # Legacy jobs have no verified identity.
        return Rooms(repo, config["roles"], config.get("private_root"), **kwargs)
    root = _pinned_root(config)
    rooms = _load(repo, config, root, **kwargs)
    if _identity(root, rooms) != config["role_notes"]:
        raise WorkflowError("岗位说明与派单时不一致，请恢复原文后再续办。")
    return rooms
