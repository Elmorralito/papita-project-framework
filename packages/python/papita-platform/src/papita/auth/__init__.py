"""Authentication and authorization (extra ``auth``).

Names are imported lazily: RBAC, :class:`Principal` and API tokens use only the
standard library, while :class:`TokenService` / OIDC need ``pyjwt[crypto]`` and
:class:`Argon2PasswordHasher` needs ``argon2-cffi``. Touching one of those names without
the extra raises ``MissingExtraError`` naming ``papita-platform[auth]``.
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from papita.auth import api_tokens
    from papita.auth.api_tokens import GeneratedToken
    from papita.auth.errors import IdentityRejectedError, InvalidTokenError, TokenExpiredError
    from papita.auth.oidc import (
        OidcIdentity,
        OidcIdTokenVerifier,
        OidcProviderConfig,
        PkcePair,
        pkce_challenge,
        pkce_pair,
        random_state,
        states_match,
    )
    from papita.auth.passwords import Argon2PasswordHasher
    from papita.auth.principal import AuthMethod, Principal, new_session_id
    from papita.auth.rbac import (
        Authorizer,
        Grant,
        GrantRepository,
        PermissionCatalog,
        ScopeAccess,
        ScopeResolver,
        UnknownPermissionError,
    )
    from papita.auth.tokens import IssuedToken, KeySpec, TokenService, VerifiedToken

_EXPORTS: dict[str, str] = {
    "api_tokens": "papita.auth",
    "GeneratedToken": "papita.auth.api_tokens",
    "IdentityRejectedError": "papita.auth.errors",
    "InvalidTokenError": "papita.auth.errors",
    "TokenExpiredError": "papita.auth.errors",
    "OidcIdentity": "papita.auth.oidc",
    "OidcIdTokenVerifier": "papita.auth.oidc",
    "OidcProviderConfig": "papita.auth.oidc",
    "PkcePair": "papita.auth.oidc",
    "pkce_challenge": "papita.auth.oidc",
    "pkce_pair": "papita.auth.oidc",
    "random_state": "papita.auth.oidc",
    "states_match": "papita.auth.oidc",
    "Argon2PasswordHasher": "papita.auth.passwords",
    "AuthMethod": "papita.auth.principal",
    "Principal": "papita.auth.principal",
    "new_session_id": "papita.auth.principal",
    "Authorizer": "papita.auth.rbac",
    "Grant": "papita.auth.rbac",
    "GrantRepository": "papita.auth.rbac",
    "PermissionCatalog": "papita.auth.rbac",
    "ScopeAccess": "papita.auth.rbac",
    "ScopeResolver": "papita.auth.rbac",
    "UnknownPermissionError": "papita.auth.rbac",
    "IssuedToken": "papita.auth.tokens",
    "KeySpec": "papita.auth.tokens",
    "TokenService": "papita.auth.tokens",
    "VerifiedToken": "papita.auth.tokens",
}

__all__ = [
    "Argon2PasswordHasher",
    "AuthMethod",
    "Authorizer",
    "GeneratedToken",
    "Grant",
    "GrantRepository",
    "IdentityRejectedError",
    "InvalidTokenError",
    "IssuedToken",
    "KeySpec",
    "OidcIdTokenVerifier",
    "OidcIdentity",
    "OidcProviderConfig",
    "PermissionCatalog",
    "PkcePair",
    "Principal",
    "ScopeAccess",
    "ScopeResolver",
    "TokenExpiredError",
    "TokenService",
    "UnknownPermissionError",
    "VerifiedToken",
    "api_tokens",
    "new_session_id",
    "pkce_challenge",
    "pkce_pair",
    "random_state",
    "states_match",
]


def __getattr__(name: str) -> Any:
    module_name = _EXPORTS.get(name)
    if module_name is None:
        raise AttributeError(f"module 'papita.auth' has no attribute {name!r}")
    if module_name == "papita.auth":
        value: Any = importlib.import_module(f"papita.auth.{name}")
    else:
        value = getattr(importlib.import_module(module_name), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(__all__)
