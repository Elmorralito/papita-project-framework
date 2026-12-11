"""Authentication errors.

Every error carries a generic client message. The optional ``reason`` is a stable,
machine-readable code meant for server-side logs and metrics only; it is never put in
``details`` so clients cannot use it as an oracle. Library exception text and token
material are never included.
"""

from __future__ import annotations

from papita.core.errors import UnauthorizedError


class InvalidTokenError(UnauthorizedError):
    """A bearer token, ticket or API token failed verification."""

    code = "INVALID_TOKEN"
    default_message = "The credentials are invalid."

    def __init__(self, reason: str = "invalid") -> None:
        super().__init__()
        self.reason = reason


class TokenExpiredError(InvalidTokenError):
    """The token was well formed and signed but its lifetime has ended."""

    code = "TOKEN_EXPIRED"
    default_message = "The credentials have expired."

    def __init__(self, reason: str = "expired") -> None:
        super().__init__(reason)


class IdentityRejectedError(UnauthorizedError):
    """An external identity proof (for example an OIDC ID token) was rejected."""

    code = "IDENTITY_REJECTED"
    default_message = "The identity could not be verified."

    def __init__(self, reason: str = "rejected") -> None:
        super().__init__()
        self.reason = reason
