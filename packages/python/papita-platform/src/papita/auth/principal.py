"""The authenticated caller as route code sees it.

Route dependencies build a :class:`Principal` after verifying credentials and pass only
that object on. Raw token claims never reach handlers, so a stale or forged role claim
cannot influence authorization (see :mod:`papita.auth.rbac`).
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass, field
from enum import StrEnum

_MAX_ID_LENGTH = 255


class AuthMethod(StrEnum):
    """How the principal proved its identity."""

    PASSWORD = "password"  # noqa: S105 - an enum label, not a credential
    OIDC = "oidc"
    API_TOKEN = "api_token"  # noqa: S105 - an enum label, not a credential
    SERVICE = "service"


@dataclass(frozen=True, slots=True)
class Principal:
    """Authenticated caller.

    ``scopes`` narrows what the credential may do (for example an API token issued for
    ``items:read`` only). ``None`` means the credential itself adds no restriction; an
    empty set means it may do nothing. Scopes never widen what live grants allow.
    """

    subject: str
    tenant_id: str | None
    session_id: str | None
    auth_method: AuthMethod
    scopes: frozenset[str] | None = None
    email: str | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if not self.subject or len(self.subject) > _MAX_ID_LENGTH:
            raise ValueError("subject must be a non-empty string of at most 255 characters")
        for name in ("tenant_id", "session_id"):
            value = getattr(self, name)
            if value is not None and (not value or len(value) > _MAX_ID_LENGTH):
                raise ValueError(f"{name} must be None or a non-empty string of at most 255 characters")
        object.__setattr__(self, "auth_method", AuthMethod(self.auth_method))
        if self.scopes is not None:
            object.__setattr__(self, "scopes", frozenset(self.scopes))

    @property
    def has_tenant(self) -> bool:
        """True when the principal is bound to a tenant."""
        return self.tenant_id is not None


def new_session_id() -> str:
    """Random, URL-safe session identifier for the ``sid`` claim (128 bits)."""
    return secrets.token_urlsafe(16)
