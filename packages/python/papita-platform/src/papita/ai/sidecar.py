"""Shared-secret authentication between an application and its AI sidecar.

Fail closed: :class:`SidecarAuth` cannot be constructed without a strong shared secret
(at least 32 characters, not a placeholder), so a sidecar can never start in an
"auth disabled" mode because a variable was left unset. Verification uses
:func:`hmac.compare_digest`.
"""

from __future__ import annotations

import hmac
import os
import re

from pydantic import SecretStr

from papita.ai.errors import AIConfigurationError
from papita.core.errors import UnauthorizedError
from papita.core.settings import require_secret

DEFAULT_SIDECAR_HEADER = "X-Sidecar-Secret"
DEFAULT_SIDECAR_ENV_VAR = "PAPITA_AI_SIDECAR_SECRET"
MIN_SHARED_SECRET_LENGTH = 32

_HEADER_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9-]{0,63}$")


class SidecarAuth:
    """Constant-time shared-secret check for sidecar requests.

    Args:
        shared_secret: The shared secret. ``None``, short (< 32 characters),
            placeholder-looking or low-entropy values are refused.
        header_name: HTTP header carrying the secret.

    Raises:
        AIConfigurationError: The secret or header name is unacceptable.
    """

    __slots__ = ("_header_name", "_secret")

    def __init__(
        self, shared_secret: SecretStr | str | None, *, header_name: str = DEFAULT_SIDECAR_HEADER
    ) -> None:
        try:
            secret = require_secret(
                shared_secret, name="sidecar shared secret", min_length=MIN_SHARED_SECRET_LENGTH
            )
        except ValueError as exc:
            raise AIConfigurationError(str(exc)) from None
        if not _HEADER_NAME.fullmatch(header_name):
            raise AIConfigurationError("header_name must be a valid HTTP header name")
        self._header_name = header_name
        self._secret = secret.get_secret_value().encode("utf-8")

    @classmethod
    def from_env(
        cls, variable: str = DEFAULT_SIDECAR_ENV_VAR, *, header_name: str = DEFAULT_SIDECAR_HEADER
    ) -> SidecarAuth:
        """Load the secret from ``variable``; refuses to start when it is unset or weak."""
        return cls(os.environ.get(variable), header_name=header_name)

    @property
    def header_name(self) -> str:
        """HTTP header carrying the shared secret."""
        return self._header_name

    def verify(self, provided: str | bytes | None) -> bool:
        """Return True only when ``provided`` equals the shared secret (constant time)."""
        if provided is None:
            return False
        candidate = provided.encode("utf-8", "surrogatepass") if isinstance(provided, str) else provided
        return hmac.compare_digest(candidate, self._secret)

    def require(self, provided: str | bytes | None) -> None:
        """Raise :class:`~papita.core.errors.UnauthorizedError` unless ``provided`` verifies."""
        if not self.verify(provided):
            raise UnauthorizedError()

    def headers(self) -> dict[str, str]:
        """Outbound headers a client attaches to authenticate to the sidecar."""
        return {self._header_name: self._secret.decode("utf-8")}

    def __repr__(self) -> str:
        return f"SidecarAuth(header_name={self._header_name!r})"
