"""Errors raised by the MCP safety layer.

All of them are :class:`~papita.core.errors.PlatformError` subclasses, so the tool envelope
renders ``code`` and ``public_message`` and never a stack trace.
"""

from __future__ import annotations

from papita.core.errors import PlatformError


class McpError(PlatformError):
    """Base for MCP safety-layer errors."""

    code = "MCP_ERROR"
    default_message = "The tool request could not be completed."


class ToolError(McpError):
    """Raise from a tool implementation to return a specific, client-safe error."""

    code = "TOOL_ERROR"


class InvalidArgumentsError(ToolError):
    """Arguments do not match the tool signature or a gate parameter is malformed."""

    code = "INVALID_ARGUMENTS"
    http_status = 422
    default_message = "The tool arguments are invalid."


class ConfirmationRequiredError(ToolError):
    """A WRITE or DESTRUCTIVE tool was called without ``confirm=True``."""

    code = "CONFIRMATION_REQUIRED"
    default_message = "This tool changes state; re-run with confirm=true after reviewing the target."


class ReasonRequiredError(ToolError):
    """A DESTRUCTIVE tool was called without a non-empty ``reason``."""

    code = "REASON_REQUIRED"
    default_message = "This tool is destructive; provide a non-empty reason."


class ToolRefusedError(ToolError):
    """The caller asked for something the safety policy never allows (e.g. a write in a smoke run)."""

    code = "TOOL_REFUSED"
    http_status = 403
    default_message = "The request was refused by the tool safety policy."


class AuditUnavailableError(McpError):
    """The audit log could not be written, so a state-changing call was refused."""

    code = "AUDIT_UNAVAILABLE"
    http_status = 503
    default_message = "The audit log is unavailable; state-changing tools are disabled."


class AuditChainError(McpError):
    """The audit log hash chain is broken; ``line`` is the first bad 1-based line number."""

    code = "AUDIT_CHAIN_BROKEN"
    http_status = 500
    default_message = "The audit log failed integrity verification."

    def __init__(self, line: int, reason: str) -> None:
        self.line = line
        self.reason = reason
        super().__init__(f"audit chain broken at line {line}: {reason}", details={"line": line})


class PlanError(McpError):
    """Base for plan store errors."""

    code = "PLAN_ERROR"


class PlanNotFoundError(PlanError):
    """No plan with that id exists (or the id is malformed)."""

    code = "PLAN_NOT_FOUND"
    http_status = 404
    default_message = "The plan was not found."


class PlanExpiredError(PlanError):
    """The plan is past its ``expires_at``."""

    code = "PLAN_EXPIRED"
    http_status = 410
    default_message = "The plan has expired; create a new one."


class PlanTamperedError(PlanError):
    """The stored plan no longer matches its digest."""

    code = "PLAN_TAMPERED"
    http_status = 409
    default_message = "The plan failed integrity verification."


class PreconditionFailedError(PlanError):
    """The target state changed since the plan was created."""

    code = "PRECONDITION_FAILED"
    http_status = 412
    default_message = "The target changed since planning; create a new plan."


class ApprovalError(McpError):
    """Base for approval errors; also used when an approval is missing."""

    code = "APPROVAL_REQUIRED"
    http_status = 403
    default_message = "A human approval is required."


class ApprovalRefusedError(ApprovalError):
    """The interactive approval was not completed (no TTY, wrong digest prefix, aborted)."""

    code = "APPROVAL_REFUSED"
    default_message = "The approval was refused."


class ApprovalSecretError(ApprovalError):
    """The approval secret is missing or too weak (fail closed)."""

    code = "APPROVAL_SECRET_INVALID"
    http_status = 500
    default_message = "The approval secret is not configured correctly."


class GrantInvalidError(ApprovalError):
    """The grant signature or binding does not match the plan."""

    code = "GRANT_INVALID"
    default_message = "The approval grant is invalid for this plan."


class GrantExpiredError(ApprovalError):
    """The grant is past its ``expires_at``."""

    code = "GRANT_EXPIRED"
    default_message = "The approval grant has expired."


class GrantReplayedError(ApprovalError):
    """The grant nonce was already used."""

    code = "GRANT_REPLAYED"
    default_message = "The approval grant was already used."
