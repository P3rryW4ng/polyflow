"""Shared, non-sensitive failures for role transports."""


class ModelCallError(RuntimeError):
    @property
    def public_message(self):
        return str(self)
