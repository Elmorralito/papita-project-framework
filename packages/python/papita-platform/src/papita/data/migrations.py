"""Alembic helpers for roles, RLS policies and append-only tables.

``*_sql`` functions are pure (easy to unit test); the wrappers execute them through
``alembic.op``. Identifiers are validated because DDL cannot use bind parameters.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable
from typing import Any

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
    allow_shared_null_select: bool = False,
    include_partitions: bool = False,
) -> list[str]:
    """ENABLE + FORCE RLS and ``USING``/``WITH CHECK`` tenant policies (re-runnable).

    ``NULLIF(..., '')`` makes an unset tenant match nothing instead of erroring.

    When ``allow_shared_null_select=True``, ``SELECT`` sees rows where ``<column> IS NULL``
    (e.g. global read-only seed rows) as well as rows matching the current tenant, while
    ``INSERT``, ``UPDATE`` and ``DELETE`` strictly require ``<column>`` to match the
    active tenant so global seed rows cannot be modified by tenants.

    When ``include_partitions=True``, every existing descendant partition reachable via
    ``pg_inherits`` (including sub-partitions) also receives ENABLE/FORCE RLS and the same
    policies so direct queries against existing partitions cannot bypass RLS. New partitions
    attached in later revisions must run ``enable_tenant_rls`` again.
    """
    table, role, column, policy = _table(table), _ident(role), _ident(column), _ident(policy)
    if not _SETTING.fullmatch(setting):
        raise ValueError(f"invalid setting name: {setting!r}")
    predicate = f"{column} = NULLIF(current_setting('{setting}', true), '')::uuid"
    policy_names = [policy, *(f"{policy}_{op}" for op in ("select", "insert", "update", "delete"))]
    statements = [
        f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY",
        f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY",
        *(f"DROP POLICY IF EXISTS {name} ON {table}" for name in policy_names),
    ]
    if allow_shared_null_select:
        select_pred = f"{column} IS NULL OR {predicate}"
        statements.extend(
            [
                f"CREATE POLICY {policy}_select ON {table} AS PERMISSIVE FOR SELECT TO {role} "
                f"USING ({select_pred})",
                f"CREATE POLICY {policy}_insert ON {table} AS PERMISSIVE FOR INSERT TO {role} "
                f"WITH CHECK ({predicate})",
                f"CREATE POLICY {policy}_update ON {table} AS PERMISSIVE FOR UPDATE TO {role} "
                f"USING ({predicate}) WITH CHECK ({predicate})",
                f"CREATE POLICY {policy}_delete ON {table} AS PERMISSIVE FOR DELETE TO {role} "
                f"USING ({predicate})",
            ]
        )
    else:
        statements.append(
            f"CREATE POLICY {policy} ON {table} AS PERMISSIVE FOR ALL TO {role} "
            f"USING ({predicate}) WITH CHECK ({predicate})"
        )
    if include_partitions:
        statements.append(
            _partition_rls_block(
                table,
                role=role,
                column=column,
                setting=setting,
                policy=policy,
                allow_shared_null_select=allow_shared_null_select,
            )
        )
    return statements


def _partition_rls_block(
    table: str,
    *,
    role: str,
    column: str,
    setting: str,
    policy: str,
    allow_shared_null_select: bool,
) -> str:
    """PL/pgSQL block applying the same RLS rules to every descendant partition."""
    predicate = "%I = NULLIF(current_setting(%L, true), %L)::uuid"
    drop_stmts = " ".join(
        f"EXECUTE format('DROP POLICY IF EXISTS %I ON %s', '{name}', part_rel);"
        for name in (policy, *(f"{policy}_{op}" for op in ("select", "insert", "update", "delete")))
    )
    if allow_shared_null_select:
        create_stmts = (
            f"EXECUTE format('CREATE POLICY %I ON %s AS PERMISSIVE FOR SELECT TO %I "
            f"USING (%I IS NULL OR {predicate})', "
            f"'{policy}_select', part_rel, '{role}', '{column}', '{column}', '{setting}', ''); "
            f"EXECUTE format('CREATE POLICY %I ON %s AS PERMISSIVE FOR INSERT TO %I "
            f"WITH CHECK ({predicate})', "
            f"'{policy}_insert', part_rel, '{role}', '{column}', '{setting}', ''); "
            f"EXECUTE format('CREATE POLICY %I ON %s AS PERMISSIVE FOR UPDATE TO %I "
            f"USING ({predicate}) WITH CHECK ({predicate})', "
            f"'{policy}_update', part_rel, '{role}', "
            f"'{column}', '{setting}', '', '{column}', '{setting}', ''); "
            f"EXECUTE format('CREATE POLICY %I ON %s AS PERMISSIVE FOR DELETE TO %I "
            f"USING ({predicate})', "
            f"'{policy}_delete', part_rel, '{role}', '{column}', '{setting}', '');"
        )
    else:
        create_stmts = (
            f"EXECUTE format('CREATE POLICY %I ON %s AS PERMISSIVE FOR ALL TO %I "
            f"USING ({predicate}) WITH CHECK ({predicate})', "
            f"'{policy}', part_rel, '{role}', "
            f"'{column}', '{setting}', '', '{column}', '{setting}', '');"
        )
    parts = [
        f"DO $$ DECLARE root_oid oid := to_regclass('{table}'); part_rel text; BEGIN",
        "FOR part_rel IN WITH RECURSIVE children(oid) AS (",
        "SELECT inhrelid FROM pg_inherits WHERE inhparent = root_oid",
        "UNION",
        "SELECT inh.inhrelid FROM pg_inherits inh JOIN children ch ON inh.inhparent = ch.oid",
        ")",
        "SELECT format('%I.%I', ns.nspname, child.relname)",
        "FROM children ch",
        "JOIN pg_class child ON child.oid = ch.oid",
        "JOIN pg_namespace ns ON ns.oid = child.relnamespace",
        "WHERE child.relkind IN ('r', 'p') LOOP",
        "EXECUTE format('ALTER TABLE %s ENABLE ROW LEVEL SECURITY', part_rel);",
        "EXECUTE format('ALTER TABLE %s FORCE ROW LEVEL SECURITY', part_rel);",
        drop_stmts,
        create_stmts,
        "END LOOP; END $$",
    ]
    return " ".join(parts)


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


def enable_tenant_rls(table: str, **kwargs: Any) -> None:
    """Migration op: see :func:`enable_tenant_rls_sql`."""
    _execute(enable_tenant_rls_sql(table, **kwargs))


def make_append_only(table: str, *, revoke_from: Iterable[str] = ("papita_app",)) -> None:
    """Migration op: see :func:`append_only_sql`."""
    _execute(append_only_sql(table, revoke_from=revoke_from))
