class DomainError(Exception):
    """An expected error safe to expose to a local MCP client."""

    def __init__(self, code: str, message: str, **details):
        super().__init__(message)
        self.code = code
        self.details = details

    def as_dict(self):
        return {"code": self.code, "message": str(self), "details": self.details}


class UncertainWrite(DomainError):
    def __init__(self, message="A write was sent but completion was not confirmed"):
        super().__init__("WRITE_UNKNOWN", message)
