"""Error types shared by the API and the agent.

``ApiError`` maps to the JSON error envelope of spec 7.1. Agent errors carry a
``failure_code`` that ends up in ``runs.failure_code``.
"""

from __future__ import annotations

from typing import Any


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, details: list[Any] | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.details = details or []


def not_found(what: str = "Resource") -> ApiError:
    return ApiError(404, "NOT_FOUND", f"{what} not found.")


def forbidden(message: str = "You do not have permission to do this.") -> ApiError:
    return ApiError(403, "FORBIDDEN", message)


def invalid_state(message: str) -> ApiError:
    return ApiError(409, "INVALID_STATE_TRANSITION", message)


# ----------------------------------------------------------------- agent-side errors
class AgentError(Exception):
    """Base for errors raised inside the agent."""

    code = "INTERNAL_ERROR"

    def __init__(self, message: str = "", code: str | None = None) -> None:
        super().__init__(message or (code or self.code))
        if code:
            self.code = code
        self.message = message or self.code


class FatalAgentError(AgentError):
    """Ends the run as FAILED with ``code``."""


class LimitReached(FatalAgentError):
    code = "LIMIT_REACHED"


class RunCancelled(AgentError):
    code = "CANCELLED"


class LLMUnavailable(FatalAgentError):
    code = "LLM_UNAVAILABLE"


class LLMOutputError(AgentError):
    """The model returned something that is not a valid tool call / plan."""

    code = "LLM_INVALID_OUTPUT"


class ToolError(AgentError):
    """Raised by a tool when execution fails. ``error_type`` follows spec 9.7."""

    def __init__(self, error_type: str, message: str, recoverable: bool | None = None) -> None:
        super().__init__(message, error_type)
        self.error_type = error_type
        self.recoverable = recoverable
