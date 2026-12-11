"""Safety layer for MCP tools: classes, envelope, gates, plans, approvals, audit and smoke tests.

Stdlib-only apart from :mod:`papita.core`; the ``mcp`` package is needed only by
:mod:`papita.mcp.server` (extra ``mcp``), which is not imported here.
"""

from papita.mcp.approval import (
    ApprovalGrant,
    FileNonceStore,
    InMemoryNonceStore,
    NonceStore,
    approve_cli,
    render_plan,
    verify_grant,
)
from papita.mcp.audit import GENESIS_HASH, AuditLog, verify_chain
from papita.mcp.errors import (
    ApprovalError,
    ApprovalRefusedError,
    ApprovalSecretError,
    AuditChainError,
    AuditUnavailableError,
    ConfirmationRequiredError,
    GrantExpiredError,
    GrantInvalidError,
    GrantReplayedError,
    InvalidArgumentsError,
    McpError,
    PlanError,
    PlanExpiredError,
    PlanNotFoundError,
    PlanTamperedError,
    PreconditionFailedError,
    ReasonRequiredError,
    ToolError,
    ToolRefusedError,
)
from papita.mcp.plans import Plan, PlanStore
from papita.mcp.redaction import SECRET_KEY_FRAGMENTS, redact
from papita.mcp.smoke import run_smoke, run_smoke_async
from papita.mcp.tools import (
    ToolClass,
    ToolResult,
    ToolSpec,
    error_envelope,
    get_tool_spec,
    ok_envelope,
    tool,
)

__all__ = [
    "GENESIS_HASH",
    "SECRET_KEY_FRAGMENTS",
    "ApprovalError",
    "ApprovalGrant",
    "ApprovalRefusedError",
    "ApprovalSecretError",
    "AuditChainError",
    "AuditLog",
    "AuditUnavailableError",
    "ConfirmationRequiredError",
    "FileNonceStore",
    "GrantExpiredError",
    "GrantInvalidError",
    "GrantReplayedError",
    "InMemoryNonceStore",
    "InvalidArgumentsError",
    "McpError",
    "NonceStore",
    "Plan",
    "PlanError",
    "PlanExpiredError",
    "PlanNotFoundError",
    "PlanStore",
    "PlanTamperedError",
    "PreconditionFailedError",
    "ReasonRequiredError",
    "ToolClass",
    "ToolError",
    "ToolRefusedError",
    "ToolResult",
    "ToolSpec",
    "approve_cli",
    "error_envelope",
    "get_tool_spec",
    "ok_envelope",
    "redact",
    "render_plan",
    "run_smoke",
    "run_smoke_async",
    "tool",
    "verify_chain",
    "verify_grant",
]
