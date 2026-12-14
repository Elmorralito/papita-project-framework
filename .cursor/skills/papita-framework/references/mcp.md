# `papita.mcp`

Extra: `papita-platform[mcp]` only for `papita.mcp.server` (registering tools on an MCP
server); the rest is stdlib plus `papita.core`. The audit log is POSIX-only (`flock`). The
safety layer for agent tools over infrastructure: classified tools, envelopes, plan -> human
approval -> apply, and a hash-chained audit log.

## Use it for

- Exposing READ, WRITE and DESTRUCTIVE tools with enforced `confirm` / `reason` /
  `plan_only` gates and a uniform result envelope.
- Destructive changes that need a human: the agent plans, a human approves on a terminal,
  the apply step verifies a one-time grant bound to the plan digest.
- Tamper-evident audit trails and read-only smoke tests.

## Quick start

```python
from datetime import timedelta
from typing import Any
from papita.mcp import (
    ApprovalError,
    ApprovalGrant,
    AuditLog,
    FileNonceStore,
    GrantInvalidError,
    PlanStore,
    ToolClass,
    run_smoke,
    tool,
    verify_grant,
)
from papita.mcp.server import register_tools

audit = AuditLog("/var/lib/acme-mcp/audit.jsonl")
plans = PlanStore("/var/lib/acme-mcp/plans", default_ttl=timedelta(minutes=15))
nonces = FileNonceStore("/var/lib/acme-mcp/nonces")


@tool(ToolClass.READ)
def list_volumes() -> list[dict[str, str]]:
    """List volumes and their state."""
    return inventory.volumes()


def plan_delete_volume(target: str) -> dict[str, Any]:
    plan = plans.create(
        "delete_volume",
        {"target": target},
        diff=[f"- volume {target}"],
        precondition=inventory.revision(target),
    )
    return {"plan_id": plan.id, "digest": plan.digest, "expires_at": plan.expires_at}


@tool(ToolClass.DESTRUCTIVE, planner=plan_delete_volume, audit=audit)
def delete_volume(
    target: str, plan_id: str | None = None, grant: dict[str, Any] | None = None
) -> dict[str, str]:
    """Delete a volume. Call with plan_only=true first; applying needs a human grant."""
    if plan_id is None or grant is None:
        raise ApprovalError()
    plan = plans.get(plan_id)
    if plan.tool != "delete_volume" or plan.args["target"] != target:
        raise GrantInvalidError()
    verify_grant(
        plan,
        ApprovalGrant.from_dict(grant),
        secret=settings.approval_secret,
        nonce_store=nonces,
        precondition=inventory.revision(target),
    )
    inventory.delete(plan.args["target"])
    return {"deleted": plan.args["target"]}


register_tools(server, [list_volumes, delete_volume])  # FastMCP / MCPServer
assert run_smoke([list_volumes])["data"]["all_passed"]
```

The human approves in a real terminal (refused without a TTY) and hands the grant back:

```python
import json
from papita.mcp import approve_cli

plan = plans.get(plan_id)
grant = approve_cli(plan, secret=settings.approval_secret)  # retype the digest prefix
print(json.dumps(grant.to_dict()))
```

## Register the server with a harness

With the `mcp` component on, `papita agents sync` renders
`.papita/templates/mcp/server.template.json`: one server entry, no secrets. Copy it into the harness
config and edit the copy there:

- Cursor: `.cursor/mcp.json`. Interpolate a variable as `${env:NAME}`.
- Claude Code: `.mcp.json` at the repository root. Interpolate a variable as `${NAME}`.

Set `command` and `args` to start your server module, and pass credentials through `env` as
references to environment variables, never as literal values. The read guard blocks reads of files
named `mcp.json`, so Cursor's `.cursor/mcp.json` cannot be read back by an agent; edit it in the
editor or regenerate it from the template instead.

## Key APIs

| Name | Purpose |
|---|---|
| `tool(tool_class, *, name=None, description=None, planner=None, audit=None, actor=None, redact_output=True, max_reason_length=500)` | Wraps sync or async tools; returns `{"ok", "data"\|"error", "warnings", "meta"}` and never raises |
| `ToolClass.READ` / `WRITE` / `DESTRUCTIVE` | No gate / `confirm=True` / `confirm=True` + `reason`, or `plan_only=True` to plan without acting |
| `ToolResult(data, warnings=())`, `ToolSpec`, `get_tool_spec(fn)`, `ok_envelope`, `error_envelope` | Envelope pieces; gate parameters are added to the public signature as keyword-only |
| `PlanStore(directory=None, *, default_ttl=timedelta(minutes=15), max_ttl=timedelta(hours=24), clock)`, `.create(tool, args, *, diff, precondition=None, ttl=None)`, `.get(plan_id, *, allow_expired=False)` | Immutable `Plan` (`id`, `tool`, `args`, `precondition`, `diff`, `created_at`, `expires_at`, `digest`); files `0o600`; diff entries containing line breaks are split into separate lines |
| `approve_cli(plan, *, secret, approver=None, input, output, isatty, ttl=timedelta(minutes=5), prefix_length=8, clock)`, `render_plan(plan)` | Interactive approval on a TTY; issues an HMAC `ApprovalGrant` with a nonce, expiry at most 1 h. The prompt escapes every field and diff entry (controls incl. newline/tab, bidi overrides, zero-width) and dumps arguments as ASCII-only JSON, so a plan cannot forge prompt lines |
| `verify_grant(plan, grant, *, secret, nonce_store, precondition=None, clock)` | Checks MAC, binding, expiry, live precondition, then burns the nonce (exactly once). Omitting `precondition` raises `PreconditionFailedError` when the plan recorded one |
| `ApprovalGrant.to_dict()` / `.from_dict()`, `NonceStore`, `InMemoryNonceStore`, `FileNonceStore(directory)` | Grant transport and replay protection; burns are fsynced (file and directory); `FileNonceStore.prune()` removes a nonce only after both its recorded expiry and `mtime + MAX_GRANT_TTL` (+ skew) have passed, so crash leftovers cannot re-enable a grant |
| `AuditLog(path, *, clock, fsync=True).append(*, actor, tool, tool_class, args, outcome, detail=None)`, `verify_chain(path, *, expected_last_hash=None, raise_on_error=False)`, `GENESIS_HASH` | Append-only JSONL, each entry hashes the previous; writes fail closed. Appending needs POSIX file locking, so it raises on Windows |
| `redact(obj, *, extra_keys=(), allow_keys=())`, `SECRET_KEY_FRAGMENTS`, `SECRET_KEY_SEGMENTS` | Recursive masking of secret-named keys (`pwd`, `pass`, `auth`, `jwt`, `otp`, `card`, `pan`, `cvv`, `cvc` only as whole key segments, so `path`/`author`/`pandas` stay visible), bearer/JWT/PEM/DSN-password/provider-token strings, and card numbers: an integer, or a span of whole digit groups in a string, is masked only when it is a 13-19 digit Luhn-valid number starting with 2-6 (a string span also takes a following expiry/CVV tail of up to 7 digits), so a card after a date or phone number is masked while long numeric ids, epoch milliseconds and hex digests stay visible; only the matched characters are replaced and the rest of the string keeps its original characters |
| `run_smoke(checks, *, name="smoke_tests")`, `run_smoke_async(...)` | Runs zero-argument READ tools only; anything else returns `TOOL_REFUSED` |
| `papita.mcp.server.register_tools(server, tools)`, `tool_annotations(tool_class)` | Adds tools with MCP annotation hints (hints only; the gates enforce) |
| `ToolError` | Raise for a client-safe `code` + message; base of the gate errors (`ConfirmationRequiredError`, `ReasonRequiredError`, `InvalidArgumentsError`, `ToolRefusedError`) |
| `ApprovalError` (`APPROVAL_REQUIRED`), `ApprovalRefusedError`, `ApprovalSecretError`, `GrantInvalidError`, `GrantExpiredError`, `GrantReplayedError` | Approval failures |
| `PlanNotFoundError`, `PlanExpiredError`, `PlanTamperedError`, `PreconditionFailedError`, `AuditUnavailableError`, `AuditChainError` | Plan and audit failures; all are `PlatformError` subclasses |

## Invariants

- Every tool uses `@tool` with an honest class: state changes are WRITE; deletes,
  shutdowns, firewall or availability changes are DESTRUCTIVE.
- DESTRUCTIVE apply MUST load the plan by id, act only on `plan.args`, and call
  `verify_grant(..., precondition=<live fingerprint>)` before acting. NEVER apply without a
  grant.
- Agents NEVER mint or approve grants: approval runs through `approve_cli` on a human's
  terminal, and the approval secret is unreadable by any process the agent can script.
- WRITE/DESTRUCTIVE tools pass `audit=`; if the `started` entry cannot be written the call
  is refused. Anchor the last hash outside the host and check it with `verify_chain`.
- NEVER pass secrets as tool arguments (plans persist args verbatim); keep
  `redact_output=True`. Raise `ToolError` subclasses for client-visible failures.
- Smoke tests run READ tools only. Use `FileNonceStore` (or a shared store) when several
  processes verify grants.
- Plan and nonce directories must be owned by the service user with no group/other access;
  the audit log directory must not be group/other writable. Every ancestor of the resolved
  directory up to `/` must be owned by root or the service user and not group/other
  writable unless sticky (like `/tmp`). Otherwise `PlanStore`, `FileNonceStore` and
  `AuditLog.append` raise `PermissionError` (POSIX; fail closed). Missing directories are
  created `0o700` regardless of the umask; existing ones are never loosened.
- A planner receives a tool's `**kwargs` flattened into keyword arguments, and plans/audit
  entries record them as top-level arguments.

## Extension points

- `planner=` for DESTRUCTIVE previews; `actor=` to record the principal (default: the bound
  principal id); `ToolResult` to attach warnings.
- Subclass `ToolError` with your own `code` and `default_message`.
- Custom `NonceStore` (implements `burn(nonce, *, expires_at)`, e.g. an atomic set-if-absent).
- `redact(..., extra_keys=..., allow_keys=...)`; `register_tools` works with any server that
  has `add_tool(fn, name=..., description=..., annotations=...)`.

## Verify

```bash
poetry run pytest -q tests/mcp
python -c "from papita.mcp import verify_chain; verify_chain('<audit.jsonl>', raise_on_error=True)"
```

## Common mistakes

- Applying with the caller's arguments instead of `plan.args`; the grant binds the plan only.
- Omitting `precondition=` in `verify_grant`: it now fails closed with `PreconditionFailedError`, so always pass the live fingerprint.
- Scripting approvals (piped input, patched `isatty`) outside tests.
- `InMemoryNonceStore` with several replicas: a grant can be replayed in another process.
- Returning error dicts by hand instead of raising; plain exceptions become `INTERNAL_ERROR`.
- Putting a token literal into `.cursor/mcp.json` or `.mcp.json`; reference an environment variable.
