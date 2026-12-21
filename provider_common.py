"""Shared, non-sensitive failures for role transports."""
from contextvars import ContextVar


# One signal per caller context. Never forward backend error text or identity.
reconnect_notice = ContextVar("reconnect_notice", default=None)


class ModelCallError(RuntimeError):
    def __init__(self, message, *, usage=None, kind="provider_error", retry_after_seconds=None):
        super().__init__(message)
        self.usage = usage
        self.kind = kind
        self.retry_after_seconds = retry_after_seconds

    @property
    def public_message(self):
        return str(self)


def token_count(data, key):
    value = data.get(key) if isinstance(data, dict) else None
    return value if type(value) is int and value >= 0 else None
