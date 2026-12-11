"""Assert that every tenant-owned table has RLS enabled, forced and a policy."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

_RLS_QUERY = """
SELECT c.relname,
       c.relrowsecurity,
       c.relforcerowsecurity,
       EXISTS (SELECT 1 FROM pg_policy p WHERE p.polrelid = c.oid) AS has_policy
FROM pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace
JOIN pg_attribute a ON a.attrelid = c.oid AND a.attname = :column AND NOT a.attisdropped
WHERE n.nspname = :schema AND c.relkind IN ('r', 'p')
"""


def assert_rls_coverage(
    connection: Any,
    *,
    schema: str = "public",
    tenant_column: str = "tenant_id",
    exempt: Iterable[str] = (),
) -> None:
    """Fail for each table with ``tenant_column`` that lacks ENABLE/FORCE RLS or a policy."""
    from sqlalchemy import text  # noqa: PLC0415

    exempt_set = set(exempt)
    rows = connection.execute(text(_RLS_QUERY), {"schema": schema, "column": tenant_column}).all()
    problems = []
    for name, enabled, forced, has_policy in rows:
        if name in exempt_set:
            continue
        missing = [
            label for label, ok in (("ENABLE", enabled), ("FORCE", forced), ("policy", has_policy)) if not ok
        ]
        if missing:
            problems.append(f"{schema}.{name}: missing {', '.join(missing)}")
    if problems:
        raise AssertionError("RLS coverage gaps:\n" + "\n".join(sorted(problems)))
