"""Assert that every tenant-owned table has RLS enabled, forced and a tenant policy."""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from typing import Any

# Postgres applies a policy to its roles and to every role holding their privileges, so the
# app role counts through inherited memberships too (PUBLIC is role oid 0).
_APPLIES_TO_ROLE = """
                 CAST(0 AS oid) = ANY (p.polroles)
                 OR EXISTS (
                     SELECT 1
                     FROM pg_roles app
                     CROSS JOIN unnest(p.polroles) AS policy_role(roleid)
                     WHERE app.rolname = :role
                       AND CASE
                           WHEN policy_role.roleid = 0 THEN false
                           ELSE pg_has_role(app.oid, policy_role.roleid, 'USAGE')
                       END
                 )
"""

# A policy counts only if it applies to the app role (or PUBLIC) and its expression references
# the tenant column; pg_depend records the columns a policy's USING/WITH CHECK expressions use.
# Permissive policies are OR-ed, so any applicable one whose USING or WITH CHECK does not read
# the tenant column voids isolation. pg_depend cannot tell the two expressions apart (nor a
# sub-select's columns from the policied table's), so the stored expression trees of permissive
# policies are returned and checked by expression_reads_column().
_RLS_QUERY = f"""
SELECT c.relname,
       c.relrowsecurity,
       c.relforcerowsecurity,
       EXISTS (
           SELECT 1
           FROM pg_policy p
           WHERE p.polrelid = c.oid
             AND ({_APPLIES_TO_ROLE})
             AND EXISTS (
                 SELECT 1
                 FROM pg_depend d
                 WHERE d.classid = CAST('pg_policy' AS regclass)
                   AND d.objid = p.oid
                   AND d.refclassid = CAST('pg_class' AS regclass)
                   AND d.refobjid = c.oid
                   AND d.refobjsubid = a.attnum
             )
       ) AS has_policy,
       ARRAY (
           SELECT ARRAY[CAST(p.polname AS text), CAST(p.polqual AS text), CAST(p.polwithcheck AS text)]
           FROM pg_policy p
           WHERE p.polrelid = c.oid
             AND p.polpermissive
             AND ({_APPLIES_TO_ROLE})
           ORDER BY p.polname
       ) AS permissive_policies,
       a.attnum
FROM pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace
JOIN pg_attribute a ON a.attrelid = c.oid AND a.attname = :column AND NOT a.attisdropped
WHERE n.nspname = :schema AND c.relkind IN ('r', 'p')
"""  # noqa: S608 - constant fragments; values are bound parameters

_NODE_TOKEN = re.compile(r"\\.|\{(\w+)|\}|:(varno|varattno|varlevelsup) (-?\d+)")


def expression_reads_column(node_tree: str, attnum: int) -> bool:
    """Whether a stored policy expression (``pg_node_tree`` text) reads the policied table's column.

    Policy expressions are parsed with the policied table as range-table entry 1. Inside a
    sub-select (``{QUERY`` node) entry 1 is the sub-select's own first table, so a Var counts
    only when its ``varlevelsup`` climbs back to the policy level: an ``EXISTS (...)`` that
    reads a same-numbered column of another table does not scope the policy, while a
    correlated reference to the policied table's column does.

    Args:
        node_tree: ``CAST(polqual AS text)`` or ``CAST(polwithcheck AS text)``.
        attnum: ``pg_attribute.attnum`` of the column.

    Returns:
        ``True`` when such a Var is found; ``False`` otherwise, including unbalanced input.
    """
    stack: list[str] = []
    depth = 0
    var: dict[str, int] = {}
    for match in _NODE_TOKEN.finditer(node_tree):
        node, field, value = match.groups()
        if node is not None:
            stack.append(node)
            depth += node == "QUERY"
            if node == "VAR":
                var = {}
        elif field is not None:
            if stack and stack[-1] == "VAR":
                var[field] = int(value)
        elif match.group(0) == "}":
            if not stack:
                return False
            closed = stack.pop()
            if closed == "QUERY":
                depth -= 1
            elif closed == "VAR" and var == {"varno": 1, "varattno": attnum, "varlevelsup": depth}:
                return True
    return False


def unscoped_policies(policies: Iterable[Sequence[str | None]] | None, attnum: int) -> list[str]:
    """Names of permissive policies whose USING or WITH CHECK does not read column ``attnum``.

    Args:
        policies: ``(name, polqual, polwithcheck)`` per policy; absent expressions are ``None``.
        attnum: ``pg_attribute.attnum`` of the tenant column.

    Returns:
        The offending policy names, in input order.
    """
    return [
        str(name)
        for name, qual, check in policies or ()
        if any(expr is not None and not expression_reads_column(expr, attnum) for expr in (qual, check))
    ]


def coverage_problems(rows: Iterable[Sequence[Any]], *, schema: str, tenant_column: str) -> list[str]:
    """Turn coverage rows into sorted problem lines (empty when every table is covered).

    Args:
        rows: ``(table, enabled, forced, has_policy, unscoped_policies)`` per tenant-owned table.
        schema: Schema the rows came from (used in messages).
        tenant_column: Tenant column name (used in messages).

    Returns:
        One line per table that is not covered.
    """
    problems = []
    for name, enabled, forced, has_policy, unscoped in rows:
        issues = [
            label for label, ok in (("ENABLE", enabled), ("FORCE", forced), ("policy", has_policy)) if not ok
        ]
        parts = [f"missing {', '.join(issues)}"] if issues else []
        parts += [
            f"permissive policy {policy} does not filter on {tenant_column}" for policy in unscoped or ()
        ]
        if parts:
            problems.append(f"{schema}.{name}: {'; '.join(parts)}")
    return sorted(problems)


def assert_rls_coverage(
    connection: Any,
    *,
    schema: str = "public",
    tenant_column: str = "tenant_id",
    exempt: Iterable[str] = (),
    app_role: str = "papita_app",
) -> None:
    """Fail for each table with ``tenant_column`` that lacks ENABLE/FORCE RLS or a tenant policy.

    A table also fails when a permissive policy that applies to ``app_role`` (directly, through
    a role it inherits, or via ``PUBLIC``) has a USING or WITH CHECK expression that does not
    reference ``tenant_column`` outside sub-selects: permissive policies are OR-ed, so such a
    policy (e.g. ``USING (true)`` or ``USING (EXISTS (SELECT 1 FROM admins ...))``) opens every
    tenant's rows.

    Args:
        connection: SQLAlchemy connection to the database under test.
        schema: Schema to inspect.
        tenant_column: Column that marks a table as tenant-owned.
        exempt: Table names to skip.
        app_role: Role the tenant policy must apply to (a ``PUBLIC`` policy also counts).

    Raises:
        AssertionError: a table is not covered, or no tenant-owned table was found at all
            (usually a wrong schema or column name, which would otherwise pass silently).
    """
    from sqlalchemy import text  # noqa: PLC0415

    exempt_set = set(exempt)
    params = {"schema": schema, "column": tenant_column, "role": app_role}
    rows = [row for row in connection.execute(text(_RLS_QUERY), params).all() if row[0] not in exempt_set]
    if not rows:
        raise AssertionError(f"no tables with a {tenant_column!r} column found in schema {schema!r}")
    covered = [
        (name, enabled, forced, has_policy, unscoped_policies(policies, attnum))
        for name, enabled, forced, has_policy, policies, attnum in rows
    ]
    problems = coverage_problems(covered, schema=schema, tenant_column=tenant_column)
    if problems:
        raise AssertionError("RLS coverage gaps:\n" + "\n".join(problems))
