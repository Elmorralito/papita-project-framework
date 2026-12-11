"""OpenID Connect: ID-token verification, provider configuration and PKCE helpers.

An external identity provider proves *who* the user is; the application then issues
its own tokens through :class:`papita.auth.tokens.TokenService`. Provider ID tokens are
never used as application sessions.

Providers are plain configuration. Build one from values published in the provider's
discovery document (``<issuer>/.well-known/openid-configuration``), fetched and
reviewed out of band, or with :meth:`OidcProviderConfig.from_discovery`::

    provider = OidcProviderConfig(
        issuer="https://idp.example.com",
        client_id="client-id-from-the-provider-console",
        authorization_endpoint="https://idp.example.com/oauth2/authorize",
        token_endpoint="https://idp.example.com/oauth2/token",
        jwks_uri="https://idp.example.com/.well-known/jwks.json",
        redirect_uri="https://app.example.com/auth/callback",
    )

For an AWS Cognito user pool the issuer is the pool's issuer URL, the JWKS lives at
``<issuer>/.well-known/jwks.json`` and ID tokens carry ``token_use="id"``; pass
``expected_claims={"token_use": "id"}`` to the verifier. For Google, take the issuer and
endpoints from its discovery document; its ID tokens use ``RS256``.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, NamedTuple, Protocol
from urllib.parse import urlencode, urlsplit

from papita.auth.errors import IdentityRejectedError
from papita.core._optional import require
from papita.core.errors import ServiceUnavailableError
from papita.core.settings import https_redirect_uri

require("jwt", extra="auth")

import jwt  # noqa: E402 - imported after the extra check

ASYMMETRIC_ALGORITHMS: frozenset[str] = frozenset(
    {"RS256", "RS384", "RS512", "PS256", "PS384", "PS512", "ES256", "ES384", "ES512"}
)
MAX_ID_TOKEN_LENGTH = 16_384
MAX_LEEWAY_SECONDS = 300
_REQUIRED_ID_TOKEN_CLAIMS = ("iss", "aud", "sub", "exp", "iat")
_VERIFIER_PATTERN = re.compile(r"^[A-Za-z0-9._~-]{43,128}$")
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


class JwksClient(Protocol):
    """What the verifier needs from a JWKS client (``jwt.PyJWKClient`` satisfies it)."""

    def get_signing_key_from_jwt(self, token: str) -> Any:
        """Return an object whose ``key`` attribute verifies ``token``'s signature."""
        ...


@dataclass(frozen=True, slots=True)
class OidcIdentity:
    """A verified external identity. ``claims`` is a read-only view of the ID token."""

    issuer: str
    subject: str
    email: str | None = field(repr=False)
    email_verified: bool
    name: str | None = field(repr=False)
    claims: Mapping[str, Any] = field(repr=False, compare=False, hash=False)


class OidcIdTokenVerifier:
    """Verify ID tokens from one issuer against its JWKS.

    Checks the signature (asymmetric algorithms only, never ``HS*`` or ``none``), the
    issuer (compared exactly, trailing slash included, as OIDC requires), audience,
    ``azp`` for multi-audience tokens, ``exp``/``iat``/``nbf``, an optional ``nonce``,
    ``email_verified`` when required and any ``expected_claims``. Signing keys are cached;
    unknown key ids trigger at most one refetch per ``cooldown`` seconds. Constructing the
    verifier performs no network I/O.
    """

    def __init__(
        self,
        issuer: str,
        audience: str | Sequence[str],
        jwks_url: str,
        *,
        algorithms: Sequence[str] = ("RS256",),
        require_email_verified: bool = True,
        leeway: int = 30,
        jwks_client: JwksClient | None = None,
        expected_claims: Mapping[str, str] | None = None,
        cache_lifespan: float = 300,
        timeout: float = 5,
        cooldown: float = 30,
    ) -> None:
        self._issuer = _https_url(issuer, name="issuer")
        jwks_url = _https_url(jwks_url, name="jwks_url")
        audiences = (audience,) if isinstance(audience, str) else tuple(audience)
        if not audiences or any(not isinstance(a, str) or not a.strip() for a in audiences):
            raise ValueError("audience must be one or more non-empty client ids")
        self._audiences = audiences
        algs = tuple(algorithms)
        if not algs or not set(algs) <= ASYMMETRIC_ALGORITHMS:
            raise ValueError(f"algorithms must be a non-empty subset of {sorted(ASYMMETRIC_ALGORITHMS)}")
        self._algorithms = algs
        if not 0 <= leeway <= MAX_LEEWAY_SECONDS:
            raise ValueError("leeway must be between 0 and 300 seconds")
        self._leeway = leeway
        self._require_email_verified = require_email_verified
        self._expected_claims = dict(expected_claims or {})
        self._jwks: JwksClient = jwks_client or jwt.PyJWKClient(
            jwks_url,
            cache_keys=True,
            lifespan=cache_lifespan,
            timeout=timeout,
            cooldown_duration=cooldown,
        )

    def __repr__(self) -> str:
        return f"OidcIdTokenVerifier(issuer={self._issuer!r}, algorithms={self._algorithms!r})"

    @property
    def issuer(self) -> str:
        """The expected ``iss`` value."""
        return self._issuer

    def verify(self, id_token: str, *, nonce: str | None = None) -> OidcIdentity:
        """Return the verified identity or raise :class:`IdentityRejectedError`.

        Pass the ``nonce`` stored with the login transaction; it is then required and
        compared in constant time. A JWKS outage raises ``ServiceUnavailableError``.
        """
        if not isinstance(id_token, str) or not id_token.strip() or len(id_token) > MAX_ID_TOKEN_LENGTH:
            raise IdentityRejectedError("malformed")
        token = id_token.strip()
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError:
            raise IdentityRejectedError("malformed") from None
        if header.get("alg") not in self._algorithms:
            raise IdentityRejectedError("algorithm")

        claims = self._decode(token)
        self._check_azp(claims)
        if nonce is not None:
            token_nonce = claims.get("nonce")
            if not isinstance(token_nonce, str) or not hmac.compare_digest(
                token_nonce.encode("utf-8"), nonce.encode("utf-8")
            ):
                raise IdentityRejectedError("nonce")
        for name, expected in self._expected_claims.items():
            if claims.get(name) != expected:
                raise IdentityRejectedError("claim_mismatch")

        subject = claims.get("sub")
        if not isinstance(subject, str) or not subject.strip() or len(subject) > 255:
            raise IdentityRejectedError("subject")
        email = _normalize_email(claims.get("email"))
        verified = _truthy(claims.get("email_verified"))
        if self._require_email_verified and (email is None or not verified):
            raise IdentityRejectedError("unverified_email")
        return OidcIdentity(
            issuer=self._issuer,
            subject=subject.strip(),
            email=email,
            email_verified=verified,
            name=_display_name(claims),
            claims=MappingProxyType(dict(claims)),
        )

    def _decode(self, token: str) -> dict[str, Any]:
        try:
            signing_key = self._jwks.get_signing_key_from_jwt(token)
        except jwt.PyJWKClientConnectionError:
            raise ServiceUnavailableError("The identity provider is unavailable.") from None
        except jwt.PyJWTError:
            raise IdentityRejectedError("signing_key") from None
        try:
            claims: dict[str, Any] = jwt.decode(
                token,
                signing_key.key,
                algorithms=list(self._algorithms),
                audience=list(self._audiences),
                issuer=self._issuer,
                leeway=self._leeway,
                options={"require": list(_REQUIRED_ID_TOKEN_CLAIMS)},
            )
        except jwt.ExpiredSignatureError:
            raise IdentityRejectedError("expired") from None
        except jwt.InvalidAudienceError:
            raise IdentityRejectedError("audience") from None
        except jwt.InvalidIssuerError:
            raise IdentityRejectedError("issuer") from None
        except jwt.PyJWTError:
            raise IdentityRejectedError("invalid") from None
        return claims

    def _check_azp(self, claims: Mapping[str, Any]) -> None:
        aud = claims.get("aud")
        azp = claims.get("azp")
        multi = isinstance(aud, list) and len(aud) > 1
        if (multi or azp is not None) and azp not in self._audiences:
            raise IdentityRejectedError("authorized_party")


@dataclass(frozen=True, slots=True)
class OidcProviderConfig:
    """Endpoints and client settings for one OIDC provider (authorization-code + PKCE).

    Every endpoint must be ``https`` (``http`` only on loopback, for local development),
    ``redirect_uri`` must be an exact URI, and ``scopes`` must include ``openid``.
    """

    issuer: str
    client_id: str
    authorization_endpoint: str
    token_endpoint: str
    jwks_uri: str
    redirect_uri: str
    scopes: tuple[str, ...] = ("openid", "email")
    algorithms: tuple[str, ...] = ("RS256",)

    def __post_init__(self) -> None:
        for name in ("issuer", "authorization_endpoint", "token_endpoint", "jwks_uri"):
            _https_url(getattr(self, name), name=name)
        https_redirect_uri(self.redirect_uri)
        if not self.client_id.strip():
            raise ValueError("client_id is required")
        scopes = tuple(self.scopes)
        if "openid" not in scopes or any(not s or " " in s for s in scopes):
            raise ValueError("scopes must include 'openid' and contain no blanks")
        object.__setattr__(self, "scopes", scopes)
        object.__setattr__(self, "algorithms", tuple(self.algorithms))

    @classmethod
    def from_discovery(
        cls,
        document: Mapping[str, Any],
        *,
        client_id: str,
        redirect_uri: str,
        scopes: Sequence[str] = ("openid", "email"),
        expected_issuer: str | None = None,
    ) -> OidcProviderConfig:
        """Build a config from an already-fetched discovery document (no network I/O).

        When ``expected_issuer`` is given, the document's ``issuer`` must match it exactly,
        which guards against a document served for the wrong provider.
        """
        try:
            issuer = str(document["issuer"])
            authorization_endpoint = str(document["authorization_endpoint"])
            token_endpoint = str(document["token_endpoint"])
            jwks_uri = str(document["jwks_uri"])
        except KeyError as exc:
            raise ValueError(f"discovery document is missing {exc.args[0]!r}") from None
        if expected_issuer is not None and issuer != expected_issuer:
            raise ValueError("discovery document issuer does not match expected_issuer")
        advertised = document.get("id_token_signing_alg_values_supported") or ["RS256"]
        algorithms = tuple(alg for alg in advertised if alg in ASYMMETRIC_ALGORITHMS)
        if not algorithms:
            raise ValueError("provider advertises no supported asymmetric signing algorithm")
        return cls(
            issuer=issuer,
            client_id=client_id,
            authorization_endpoint=authorization_endpoint,
            token_endpoint=token_endpoint,
            jwks_uri=jwks_uri,
            redirect_uri=redirect_uri,
            scopes=tuple(scopes),
            algorithms=algorithms,
        )

    def authorization_url(
        self,
        *,
        state: str,
        code_challenge: str,
        nonce: str | None = None,
        extra_params: Mapping[str, str] | None = None,
    ) -> str:
        """Authorize URL for the code flow with an ``S256`` PKCE challenge."""
        if not state or not code_challenge:
            raise ValueError("state and code_challenge are required")
        params: dict[str, str] = dict(extra_params or {})
        reserved = {
            "client_id",
            "redirect_uri",
            "response_type",
            "scope",
            "state",
            "nonce",
            "code_challenge",
            "code_challenge_method",
        }
        if reserved.intersection(params):
            raise ValueError("extra_params may not override protocol parameters")
        params.update(
            {
                "client_id": self.client_id,
                "redirect_uri": self.redirect_uri,
                "response_type": "code",
                "scope": " ".join(self.scopes),
                "state": state,
                "code_challenge": code_challenge,
                "code_challenge_method": "S256",
            }
        )
        if nonce is not None:
            params["nonce"] = nonce
        separator = "&" if urlsplit(self.authorization_endpoint).query else "?"
        return f"{self.authorization_endpoint}{separator}{urlencode(params)}"

    def id_token_verifier(self, **kwargs: Any) -> OidcIdTokenVerifier:
        """An :class:`OidcIdTokenVerifier` for this provider; ``kwargs`` are forwarded."""
        kwargs.setdefault("algorithms", self.algorithms)
        return OidcIdTokenVerifier(self.issuer, self.client_id, self.jwks_uri, **kwargs)


class PkcePair(NamedTuple):
    """A PKCE code verifier (keep server-side) and its ``S256`` challenge (send)."""

    verifier: str
    challenge: str


def pkce_challenge(verifier: str) -> str:
    """``S256`` challenge for ``verifier`` (RFC 7636: 43-128 unreserved characters)."""
    if not _VERIFIER_PATTERN.fullmatch(verifier):
        raise ValueError("code verifier must be 43-128 characters of [A-Za-z0-9._~-]")
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def pkce_pair() -> PkcePair:
    """New PKCE verifier (512 bits of randomness) and its ``S256`` challenge."""
    verifier = secrets.token_urlsafe(64)
    return PkcePair(verifier=verifier, challenge=pkce_challenge(verifier))


def random_state(nbytes: int = 32) -> str:
    """Unguessable ``state`` (or ``nonce``) value; at least 16 bytes of randomness."""
    if nbytes < 16:
        raise ValueError("nbytes must be at least 16")
    return secrets.token_urlsafe(nbytes)


def states_match(expected: str | None, presented: str | None) -> bool:
    """Constant-time ``state`` comparison; ``False`` when either side is missing."""
    if not expected or not presented:
        return False
    return hmac.compare_digest(expected.encode("utf-8"), presented.encode("utf-8"))


def _https_url(value: str, *, name: str) -> str:
    parts = urlsplit(value)
    loopback = parts.hostname in _LOOPBACK_HOSTS
    if parts.scheme != "https" and not (parts.scheme == "http" and loopback):
        raise ValueError(f"{name} must use https")
    if not parts.hostname or parts.username or parts.password or parts.fragment:
        raise ValueError(f"{name} must be an absolute URL without userinfo or fragment")
    return value


def _truthy(value: object) -> bool:
    if value is True:
        return True
    return isinstance(value, str) and value.strip().lower() == "true"


def _normalize_email(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    email = value.strip().lower()
    local, sep, domain = email.partition("@")
    if not sep or not local or not domain or "@" in domain or len(email) > 320:
        return None
    return email


def _display_name(claims: Mapping[str, Any]) -> str | None:
    for key in ("name", "preferred_username"):
        value = claims.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()[:255]
    given = claims.get("given_name")
    family = claims.get("family_name")
    parts = [p.strip() for p in (given, family) if isinstance(p, str) and p.strip()]
    return " ".join(parts)[:255] if parts else None
