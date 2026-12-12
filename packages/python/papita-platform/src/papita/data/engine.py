"""Engine construction with safe defaults."""

from __future__ import annotations

from typing import Any

from pydantic import SecretStr
from sqlalchemy import Engine, create_engine
from sqlalchemy.engine import make_url


def build_engine(
    url: str | SecretStr,
    *,
    pool_size: int = 5,
    max_overflow: int = 5,
    pool_recycle: int = 1800,
    statement_timeout_ms: int | None = 30_000,
    application_name: str | None = None,
    allow_sqlite: bool = False,
    **kwargs: Any,
) -> Engine:
    """Create a pooled engine.

    PostgreSQL gets ``pool_pre_ping``, a server-side ``statement_timeout`` and an
    ``application_name``. Every other backend is refused because tenant isolation relies on
    PostgreSQL row-level security; SQLite alone may be allowed with ``allow_sqlite`` for local
    tooling. ``echo`` is never enabled here: SQL logs can contain bound secrets.
    """
    raw = url.get_secret_value() if isinstance(url, SecretStr) else url
    if not raw:
        raise ValueError("database URL is empty")
    parsed = make_url(raw)
    backend = parsed.get_backend_name()
    if backend == "sqlite" and not allow_sqlite:
        raise ValueError("SQLite has no row-level security; pass allow_sqlite=True for local tooling only")
    if backend not in {"postgresql", "sqlite"}:
        raise ValueError(
            f"unsupported database backend {backend!r}: only PostgreSQL provides row-level security"
        )
    kwargs.pop("echo", None)
    if backend == "postgresql":
        options = []
        if statement_timeout_ms is not None:
            options.append(f"-c statement_timeout={int(statement_timeout_ms)}")
        connect_args: dict[str, Any] = dict(kwargs.pop("connect_args", {}))
        if options:
            connect_args.setdefault("options", " ".join(options))
        if application_name:
            connect_args.setdefault("application_name", application_name)
        return create_engine(
            parsed,
            pool_pre_ping=True,
            pool_size=pool_size,
            max_overflow=max_overflow,
            pool_recycle=pool_recycle,
            connect_args=connect_args,
            **kwargs,
        )
    return create_engine(parsed, **kwargs)
