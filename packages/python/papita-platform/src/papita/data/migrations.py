"""Alembic helpers for roles, RLS policies and append-only tables.

``*_sql`` functions are pure (easy to unit test); the wrappers execute them through
``alembic.op``. Identifiers are validated because DDL cannot use bind parameters.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable

_IDENT = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")
_QUALIFIED = re.compile(r"^([a-z_][a-z0-9_]{0,62}\.)?[a-z_][a-z0-9_]{0,62}$")
_SETTING = re.compile(r"^[a-z_][a-z0-9_]*\.[a-z_][a-z0-9_]*$")
_PRIVILEGES = frozenset({"SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER"})


def _ident(value: str) -> str:
    if not _IDENT.fullmatch(value):
        raise ValueError(f"invalid SQL identifier: {value!r}")
    return value


def _table(value: str) -> str:
    if not _QUALIFIED.fullmatch(value):
        raise ValueError(f"invalid table name: {value!r}")
    return value


def create_app_role_sql(role: str) -> str:
    """Idempotently create a ``NOLOGIN NOBYPASSRLS`` role used via ``SET LOCAL ROLE``.

    A pre-existing role with that name is refused if it is a superuser or has BYPASSRLS,
    since every tenant policy would silently not apply to it.
    """
    role = _ident(role)
    exists = f"SELECT 1 FROM pg_roles WHERE rolname = '{role}'"  # noqa: S608 - validated identifier
    return (
        f"DO $$ BEGIN IF NOT EXISTS ({exists}) THEN CREATE ROLE {role} NOLOGIN NOBYPASSRLS; "
        f"ELSIF EXISTS ({exists} AND (rolbypassrls OR rolsuper)) THEN "
        f"RAISE EXCEPTION 'role {role} bypasses row-level security (SUPERUSER or BYPASSRLS)' "
        "USING ERRCODE = '42501'; END IF; END $$"
    )


def grant_role_to_sql(role: str, member: str) -> str:
    """Let the login user switch to ``role``."""
    return f"GRANT {_ident(role)} TO {_ident(member)}"


def grant_sql(table: str, role: str, privileges: Iterable[str]) -> str:
    """``GRANT <privileges> ON <table> TO <role>``."""
    privs = [p.upper() for p in privileges]
    if not privs or set(privs) - _PRIVILEGES:
        raise ValueError(f"invalid privileges: {privs}")
    return f"GRANT {', '.join(privs)} ON {_table(table)} TO {_ident(role)}"


def enable_tenant_rls_sql(
    table: str,
    *,
    role: str = "papita_app",
    column: str = "tenant_id",
    setting: str = "app.tenant_id",
    policy: str = "tenant_isolation",
) -> list[str]:
    """ENABLE + FORCE RLS and a ``USING``/``WITH CHECK`` tenant policy (re-runnable).

    ``NULLIF(..., '')`` makes an unset tenant match nothing instead of erroring.
    """
    table, role, column, policy = _table(table), _ident(role), _ident(column), _ident(policy)
    if not _SETTING.fullmatch(setting):
        raise ValueError(f"invalid setting name: {setting!r}")
    predicate = f"{column} = NULLIF(current_setting('{setting}', true), '')::uuid"
    return [
        f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY",
        f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY",
        f"DROP POLICY IF EXISTS {policy} ON {table}",
        f"CREATE POLICY {policy} ON {table} AS PERMISSIVE FOR ALL TO {role} "
        f"USING ({predicate}) WITH CHECK ({predicate})",
    ]


REJECT_MUTATION_FUNCTION = "papita_reject_mutation"
_MAX_IDENTIFIER_BYTES = 63
_TRIGGER_SUFFIXES = ("_append_only", "_no_truncate")


def _trigger_base(table: str) -> str:
    """Trigger-name stem; long names get a hash so Postgres never truncates them together."""
    base = table.replace(".", "_")
    limit = _MAX_IDENTIFIER_BYTES - max(map(len, _TRIGGER_SUFFIXES))
    if len(base) <= limit:
        return base
    digest = hashlib.sha256(table.encode("utf-8")).hexdigest()[:12]
    return f"{base[: limit - len(digest) - 1]}_{digest}"


def append_only_sql(table: str, *, revoke_from: Iterable[str] = ("papita_app",)) -> list[str]:
    """Make ``table`` append-only: triggers block UPDATE/DELETE/TRUNCATE, grants revoked.

    Triggers alone are bypassable by a table owner disabling them; the REVOKE closes that
    for the app role, so both layers are applied.
    """
    table = _table(table)
    trigger_base = _trigger_base(table)
    statements = [
        f"CREATE OR REPLACE FUNCTION {REJECT_MUTATION_FUNCTION}() RETURNS trigger "
        "LANGUAGE plpgsql AS $$ BEGIN "
        "RAISE EXCEPTION 'table % is append-only', TG_TABLE_NAME USING ERRCODE = '42501'; "
        "END $$",
        f"DROP TRIGGER IF EXISTS {trigger_base}_append_only ON {table}",
        f"CREATE TRIGGER {trigger_base}_append_only BEFORE UPDATE OR DELETE ON {table} "
        f"FOR EACH ROW EXECUTE FUNCTION {REJECT_MUTATION_FUNCTION}()",
        f"DROP TRIGGER IF EXISTS {trigger_base}_no_truncate ON {table}",
        f"CREATE TRIGGER {trigger_base}_no_truncate BEFORE TRUNCATE ON {table} "
        f"FOR EACH STATEMENT EXECUTE FUNCTION {REJECT_MUTATION_FUNCTION}()",
    ]
    statements += [f"REVOKE UPDATE, DELETE, TRUNCATE ON {table} FROM {_ident(r)}" for r in revoke_from]
    return statements


def _execute(statements: str | list[str]) -> None:
    from alembic import op  # noqa: PLC0415 - only inside migrations

    for statement in [statements] if isinstance(statements, str) else statements:
        op.execute(statement)


def create_app_role(role: str = "papita_app", *, member: str | None = None) -> None:
    """Migration op: create the RLS app role (and grant it to ``member``)."""
    _execute(create_app_role_sql(role))
    if member:
        _execute(grant_role_to_sql(role, member))


def grant(
    table: str, role: str = "papita_app", privileges: Iterable[str] = ("SELECT", "INSERT", "UPDATE", "DELETE")
) -> None:
    """Migration op: grant table privileges to the app role."""
    _execute(grant_sql(table, role, privileges))


def enable_tenant_rls(table: str, **kwargs: str) -> None:
    """Migration op: see :func:`enable_tenant_rls_sql`."""
    _execute(enable_tenant_rls_sql(table, **kwargs))


def make_append_only(table: str, *, revoke_from: Iterable[str] = ("papita_app",)) -> None:
    """Migration op: see :func:`append_only_sql`."""
    _execute(append_only_sql(table, revoke_from=revoke_from))
