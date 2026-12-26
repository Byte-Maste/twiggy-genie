# Errors: one error type with a stable code, used by both REST and MCP.
# REST turns it into {"code", "message", "details"}. MCP turns it into ToolError("CODE: message").

from typing import Any


class AppError(Exception):
    # code is stable (tests and the model rely on it); message is for people.
    def __init__(self, code: str, message: str, status: int = 400, details: Any = None):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.status = status
        self.details = details


# Used for missing records AND for other users' records, so nobody learns what exists.
def not_found(what: str = "Resource") -> AppError:
    return AppError("NOT_FOUND", f"{what} not found", 404)


# A missing, wrong or revoked token.
def unauthorized(message: str = "Missing or invalid bearer token") -> AppError:
    return AppError("UNAUTHORIZED", message, 401)
