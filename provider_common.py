"""Shared, non-sensitive failures for role transports."""


class ModelCallError(RuntimeError):
    def __init__(self, message, *, usage=None, kind="provider_error"):
        super().__init__(message)
        self.usage = usage
        self.kind = kind

    @property
    def public_message(self):
        return str(self)


def token_count(data, key):
    value = data.get(key) if isinstance(data, dict) else None
    return value if type(value) is int and value >= 0 else None
