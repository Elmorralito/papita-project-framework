"""Purpose-bound JWTs issued and verified by the application itself.

Each purpose (``access``, ``selection``, ``refresh``, ...) has its own key, issuer,
audience, lifetime and algorithm. Tokens carry a ``pur`` claim and verification checks
audience, issuer and purpose together, so a short-lived selection ticket can never be
redeemed as an access token even when both come from the same service. Two purposes
may not share an audience or a key.

Example::

    tokens = TokenService(
        {
            "access": KeySpec(
                issuer="https://api.example.com",
                audience="api.example.com/access",
                ttl=timedelta(minutes=15),
                secret=settings.access_token_secret,
            ),
            "selection": KeySpec(
                issuer="https://api.example.com",
                audience="api.example.com/selection",
                ttl=timedelta(minutes=5),
                secret=settings.selection_token_secret,
            ),
        }
    )
    issued = tokens.issue("access", user_id, claims={"tid": tenant_id, "sid": session_id})
    verified = tokens.verify("access", issued.token)
"""

from __future__ import annotations

import base64
import hashlib
import math
import re
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from types import MappingProxyType
from typing import Any

from pydantic import SecretStr

from papita.auth.errors import InvalidTokenError, TokenExpiredError
from papita.auth.principal import AuthMethod, Principal
from papita.core._optional import require
from papita.core.settings import require_secret

require("jwt", extra="auth")
require("cryptography", extra="auth")

import jwt  # noqa: E402 - imported after the extra check
from cryptography.hazmat.primitives import serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import ec, rsa  # noqa: E402
from jwt.algorithms import ECAlgorithm, RSAAlgorithm  # noqa: E402

ALLOWED_ALGORITHMS: frozenset[str] = frozenset({"HS256", "RS256", "ES256"})
PURPOSE_CLAIM = "pur"
REQUIRED_CLAIMS: tuple[str, ...] = ("exp", "iat", "iss", "aud", "sub", "jti")
RESERVED_CLAIMS: frozenset[str] = frozenset({*REQUIRED_CLAIMS, "nbf", PURPOSE_CLAIM})
MAX_TOKEN_LENGTH = 8192
MIN_HMAC_SECRET_LENGTH = 32
MIN_RSA_KEY_BITS = 2048
MAX_LEEWAY = timedelta(minutes=5)

_PURPOSE_PATTERN = re.compile(r"^[a-z][a-z0-9_.-]{0,31}$")
_MAX_ID_LENGTH = 255
_MAX_NUMERIC_DATE = 253_402_300_799  # 9999-12-31T23:59:59Z, the last instant datetime can represent


@dataclass(frozen=True, slots=True)
class KeySpec:
    """Signing configuration for one token purpose.

    ``HS256`` needs ``secret`` (at least 32 characters, not a placeholder). ``RS256`` and
    ``ES256`` take PEM keys: ``private_key`` to sign (its public half verifies), or only
    ``public_key`` for a verify-only purpose. RSA keys must be at least 2048 bits and EC
    keys must use P-256. ``previous_secrets`` / ``previous_public_keys`` keep accepting
    tokens signed before a key rotation; new tokens are always signed with the current key.
    """

    issuer: str
    audience: str
    ttl: timedelta
    algorithm: str = "HS256"
    secret: SecretStr | str | None = field(default=None, repr=False)
    private_key: str | bytes | None = field(default=None, repr=False)
    public_key: str | bytes | None = None
    previous_secrets: tuple[SecretStr | str, ...] = field(default=(), repr=False)
    previous_public_keys: tuple[str | bytes, ...] = ()

    def __post_init__(self) -> None:
        if self.algorithm not in ALLOWED_ALGORITHMS:
            raise ValueError(f"algorithm must be one of {sorted(ALLOWED_ALGORITHMS)}")
        if not self.issuer.strip() or not self.audience.strip():
            raise ValueError("issuer and audience are required")
        if self.ttl <= timedelta(0):
            raise ValueError("ttl must be positive")
        if self.algorithm == "HS256":
            if self.private_key is not None or self.public_key is not None or self.previous_public_keys:
                raise ValueError("HS256 uses 'secret' only; asymmetric keys are not allowed")
            object.__setattr__(self, "secret", _hmac_secret(self.secret, name="secret"))
            object.__setattr__(
                self,
                "previous_secrets",
                tuple(_hmac_secret(value, name="previous_secrets") for value in self.previous_secrets),
            )
        else:
            if self.secret is not None or self.previous_secrets:
                raise ValueError(f"{self.algorithm} uses PEM keys; 'secret' is only for HS256")
            if self.private_key is None and self.public_key is None:
                raise ValueError(f"{self.algorithm} needs private_key (to sign) or public_key (to verify)")

    @property
    def can_sign(self) -> bool:
        """True when this purpose holds a signing key (not verify-only)."""
        return self.secret is not None or self.private_key is not None


@dataclass(frozen=True, slots=True)
class IssuedToken:
    """A freshly signed token plus the metadata clients and session stores need."""

    token: str = field(repr=False)
    purpose: str
    jti: str
    issued_at: datetime
    expires_at: datetime

    @property
    def expires_in(self) -> int:
        """Whole seconds until expiry (at least 1), for ``expires_in`` responses."""
        return max(1, int((self.expires_at - self.issued_at).total_seconds()))


@dataclass(frozen=True, slots=True)
class VerifiedToken:
    """The validated contents of a token. ``claims`` is a read-only view."""

    purpose: str
    subject: str
    jti: str
    issued_at: datetime
    expires_at: datetime
    claims: Mapping[str, Any] = field(repr=False, compare=False, hash=False)

    def claim(self, name: str, default: Any = None) -> Any:
        """Return one claim, or ``default`` when it is absent."""
        return self.claims.get(name, default)

    def to_principal(
        self,
        *,
        auth_method: AuthMethod,
        tenant_claim: str = "tid",
        session_claim: str = "sid",
        email_claim: str | None = "email",
        scopes_claim: str | None = None,
    ) -> Principal:
        """Build the :class:`Principal` route code receives.

        Role claims are deliberately ignored; authorization reads live grants.
        """
        try:
            return Principal(
                subject=self.subject,
                tenant_id=_optional_str(self.claims, tenant_claim),
                session_id=_optional_str(self.claims, session_claim),
                auth_method=auth_method,
                scopes=_optional_scopes(self.claims, scopes_claim),
                email=_optional_str(self.claims, email_claim) if email_claim else None,
            )
        except (TypeError, ValueError):
            raise InvalidTokenError("claims") from None


@dataclass(frozen=True, slots=True)
class _Material:
    spec: KeySpec
    signing_key: Any
    signing_kid: str | None
    verification_keys: tuple[Any, ...]
    fingerprints: frozenset[str]


class TokenService:
    """Issue and verify JWTs for a fixed set of purposes.

    ``leeway`` tolerates clock skew between services (at most five minutes). ``clock``
    is injectable for tests and must return the current UTC time; both ``issue`` and
    ``verify`` read it, so ``exp``, ``nbf`` and ``iat`` are checked against the same clock
    that stamps new tokens.
    """

    def __init__(
        self,
        keys: Mapping[str, KeySpec],
        *,
        leeway: timedelta = timedelta(0),
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if not keys:
            raise ValueError("at least one token purpose is required")
        if not timedelta(0) <= leeway <= MAX_LEEWAY:
            raise ValueError("leeway must be between 0 and 5 minutes")
        materials: dict[str, _Material] = {}
        audiences: dict[str, str] = {}
        for purpose, spec in keys.items():
            if not _PURPOSE_PATTERN.fullmatch(purpose):
                raise ValueError(f"invalid token purpose {purpose!r}")
            if not isinstance(spec, KeySpec):
                raise TypeError(f"keys[{purpose!r}] must be a KeySpec")
            if spec.audience in audiences:
                raise ValueError(
                    f"purposes {audiences[spec.audience]!r} and {purpose!r} share an audience; "
                    "give each purpose its own"
                )
            audiences[spec.audience] = purpose
            material = _load_material(purpose, spec)
            for other, existing in materials.items():
                if material.fingerprints & existing.fingerprints:
                    raise ValueError(f"purposes {other!r} and {purpose!r} share a key; give each its own")
            materials[purpose] = material
        self._materials = materials
        self._leeway = leeway
        self._clock = clock or _utcnow

    def __repr__(self) -> str:
        return f"TokenService(purposes={sorted(self._materials)})"

    @property
    def purposes(self) -> frozenset[str]:
        """Configured purposes."""
        return frozenset(self._materials)

    def spec(self, purpose: str) -> KeySpec:
        """The :class:`KeySpec` for ``purpose``."""
        return self._material(purpose).spec

    def issue(
        self,
        purpose: str,
        subject: str,
        *,
        claims: Mapping[str, Any] | None = None,
        ttl: timedelta | None = None,
        not_after: datetime | None = None,
    ) -> IssuedToken:
        """Sign a token for ``subject``.

        ``ttl`` may shorten, never extend, the purpose lifetime. ``not_after`` caps the
        expiry at an absolute instant such as the end of a server-side session; when that
        instant has already passed, :class:`TokenExpiredError` is raised. Custom ``claims``
        may not override registered claims or ``pur``.
        """
        material = self._material(purpose)
        spec = material.spec
        if material.signing_key is None:
            raise ValueError(f"purpose {purpose!r} is verify-only")
        if not isinstance(subject, str) or not subject or len(subject) > _MAX_ID_LENGTH:
            raise ValueError("subject must be a non-empty string of at most 255 characters")
        lifetime = spec.ttl if ttl is None else ttl
        if lifetime <= timedelta(0) or lifetime > spec.ttl:
            raise ValueError("ttl must be positive and must not exceed the purpose's ttl")
        extra = dict(claims or {})
        clashing = RESERVED_CLAIMS.intersection(extra)
        if clashing:
            raise ValueError(f"claims may not override reserved claims: {sorted(clashing)}")

        now = _as_utc(self._clock()).replace(microsecond=0)
        expires_at = now + lifetime
        if not_after is not None:
            cap = _as_utc(not_after)
            if cap <= now:
                raise TokenExpiredError("session_ended")
            expires_at = min(expires_at, cap)
        jti = str(uuid.uuid4())
        payload: dict[str, Any] = {
            **extra,
            "iss": spec.issuer,
            "aud": spec.audience,
            "sub": subject,
            "iat": int(now.timestamp()),
            "nbf": int(now.timestamp()),
            "exp": int(expires_at.timestamp()),
            "jti": jti,
            PURPOSE_CLAIM: purpose,
        }
        headers: dict[str, str] = {"typ": "JWT"}
        if material.signing_kid is not None:
            headers["kid"] = material.signing_kid
        token = jwt.encode(payload, material.signing_key, algorithm=spec.algorithm, headers=headers)
        return IssuedToken(token=token, purpose=purpose, jti=jti, issued_at=now, expires_at=expires_at)

    def public_jwks(self, *purposes: str) -> dict[str, list[dict[str, Any]]]:
        """Export RFC 7517 public JWKs for asymmetric purposes (current and previous keys).

        When ``purposes`` is omitted, every configured asymmetric purpose is included in
        deterministic purpose order and symmetric (``HS256``) purposes are skipped. Naming an
        ``HS256`` or unknown purpose explicitly raises :class:`ValueError`.
        """
        selected = purposes or tuple(
            name for name in sorted(self._materials) if self._materials[name].spec.algorithm != "HS256"
        )
        keys: list[dict[str, Any]] = []
        seen_kids: set[str] = set()
        for purpose in selected:
            material = self._material(purpose)
            spec = material.spec
            if spec.algorithm == "HS256":
                raise ValueError(f"purpose {purpose!r} uses HS256 and cannot be exported in a public JWKS")
            for pub_key in material.verification_keys:
                kid = _key_id(pub_key)
                if kid in seen_kids:
                    continue
                seen_kids.add(kid)
                keys.append(_public_jwk(pub_key, algorithm=spec.algorithm, kid=kid))
        return {"keys": keys}

    def verify(self, purpose: str, token: str) -> VerifiedToken:
        """Validate ``token`` for ``purpose`` or raise :class:`InvalidTokenError`.

        Signature, ``exp``, ``nbf``, ``iat``, issuer, exact audience and ``pur`` are all
        checked, and ``exp``, ``iat``, ``iss``, ``aud``, ``sub`` and ``jti`` must be
        present. Time claims must be finite JSON numbers and are compared with the
        service's ``clock`` and ``leeway``. :class:`TokenExpiredError` is raised only for
        authentic tokens.
        """
        material = self._material(purpose)
        spec = material.spec
        if not isinstance(token, str) or not token or len(token) > MAX_TOKEN_LENGTH:
            raise InvalidTokenError("malformed")
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError:
            raise InvalidTokenError("malformed") from None
        if header.get("alg") != spec.algorithm:
            raise InvalidTokenError("algorithm")

        payload = self._decode(token, material)
        if payload.get(PURPOSE_CLAIM) != purpose:
            raise InvalidTokenError("purpose")
        subject = payload.get("sub")
        jti = payload.get("jti")
        if not isinstance(subject, str) or not subject or len(subject) > _MAX_ID_LENGTH:
            raise InvalidTokenError("subject")
        if not isinstance(jti, str) or not jti or len(jti) > _MAX_ID_LENGTH:
            raise InvalidTokenError("jti")
        return VerifiedToken(
            purpose=purpose,
            subject=subject,
            jti=jti,
            issued_at=datetime.fromtimestamp(float(payload["iat"]), UTC),
            expires_at=datetime.fromtimestamp(float(payload["exp"]), UTC),
            claims=MappingProxyType(dict(payload)),
        )

    def _material(self, purpose: str) -> _Material:
        material = self._materials.get(purpose)
        if material is None:
            raise ValueError(f"unknown token purpose {purpose!r}")
        return material

    def _decode(self, token: str, material: _Material) -> dict[str, Any]:
        spec = material.spec
        for key in material.verification_keys:
            try:
                payload: dict[str, Any] = jwt.decode(
                    token,
                    key,
                    algorithms=[spec.algorithm],
                    audience=spec.audience,
                    issuer=spec.issuer,
                    options={
                        "require": list(REQUIRED_CLAIMS),
                        "strict_aud": True,
                        "verify_exp": False,
                        "verify_nbf": False,
                        "verify_iat": False,
                    },
                )
            except jwt.InvalidSignatureError:
                continue
            except jwt.InvalidAudienceError:
                raise InvalidTokenError("audience") from None
            except jwt.InvalidIssuerError:
                raise InvalidTokenError("issuer") from None
            except jwt.MissingRequiredClaimError:
                raise InvalidTokenError("missing_claim") from None
            except jwt.PyJWTError:
                raise InvalidTokenError("invalid") from None
            self._check_times(payload)
            return payload
        raise InvalidTokenError("signature")

    def _check_times(self, payload: Mapping[str, Any]) -> None:
        now = _as_utc(self._clock()).timestamp()
        leeway = self._leeway.total_seconds()
        exp, iat, nbf = payload["exp"], payload["iat"], payload.get("nbf", payload["iat"])
        if not all(_is_numeric_date(value) for value in (exp, iat, nbf)):
            raise InvalidTokenError("invalid")
        if iat > now + leeway or nbf > now + leeway:
            raise InvalidTokenError("invalid")
        if exp <= now - leeway:
            raise TokenExpiredError()


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _is_numeric_date(value: object) -> bool:
    if not isinstance(value, int | float) or isinstance(value, bool) or not math.isfinite(value):
        return False
    return 0 <= value <= _MAX_NUMERIC_DATE


def _hmac_secret(value: SecretStr | str | None, *, name: str) -> SecretStr:
    return require_secret(value, name=name, min_length=MIN_HMAC_SECRET_LENGTH)


def _optional_str(claims: Mapping[str, Any], name: str) -> str | None:
    value = claims.get(name)
    if value is None:
        return None
    if not isinstance(value, str):
        raise TypeError(f"claim {name!r} must be a string")
    return value


def _optional_scopes(claims: Mapping[str, Any], name: str | None) -> frozenset[str] | None:
    if name is None or name not in claims:
        return None
    value = claims[name]
    if isinstance(value, str):
        return frozenset(value.split())
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return frozenset(value)
    raise TypeError(f"claim {name!r} must be a space-separated string or a list of strings")


def _load_material(purpose: str, spec: KeySpec) -> _Material:
    if spec.algorithm == "HS256":
        secrets_bytes = tuple(
            (value.get_secret_value() if isinstance(value, SecretStr) else value).encode("utf-8")
            for value in (spec.secret, *spec.previous_secrets)
            if value is not None
        )
        return _Material(
            spec=spec,
            signing_key=secrets_bytes[0],
            signing_kid=None,
            verification_keys=secrets_bytes,
            fingerprints=frozenset(hashlib.sha256(b"hs:" + item).hexdigest() for item in secrets_bytes),
        )

    private = None
    public: rsa.RSAPublicKey | ec.EllipticCurvePublicKey
    if spec.private_key is not None:
        private = _load_private(purpose, spec.algorithm, spec.private_key)
        public = private.public_key()
        if spec.public_key is not None and _public_der(
            _load_public(purpose, spec.algorithm, spec.public_key)
        ) != _public_der(public):
            raise ValueError(f"{purpose}: public_key does not match private_key")
    else:
        public = _load_public(purpose, spec.algorithm, spec.public_key or b"")
    verification = (
        public,
        *(_load_public(purpose, spec.algorithm, pem) for pem in spec.previous_public_keys),
    )
    return _Material(
        spec=spec,
        signing_key=private,
        signing_kid=_key_id(public) if private is not None else None,
        verification_keys=verification,
        fingerprints=frozenset(hashlib.sha256(b"pk:" + _public_der(key)).hexdigest() for key in verification),
    )


def _pem_bytes(value: str | bytes) -> bytes:
    return value.encode("ascii") if isinstance(value, str) else value


def _load_private(
    purpose: str, algorithm: str, pem: str | bytes
) -> rsa.RSAPrivateKey | ec.EllipticCurvePrivateKey:
    try:
        key = serialization.load_pem_private_key(_pem_bytes(pem), password=None)
    except (ValueError, TypeError, UnicodeError):
        raise ValueError(f"{purpose}: private_key is not an unencrypted PEM private key") from None
    if isinstance(key, rsa.RSAPrivateKey | ec.EllipticCurvePrivateKey):
        _check_key(purpose, algorithm, key)
        return key
    raise ValueError(f"{purpose}: private_key type does not match {algorithm}")


def _load_public(
    purpose: str, algorithm: str, pem: str | bytes
) -> rsa.RSAPublicKey | ec.EllipticCurvePublicKey:
    try:
        key = serialization.load_pem_public_key(_pem_bytes(pem))
    except (ValueError, TypeError, UnicodeError):
        raise ValueError(f"{purpose}: public key is not a PEM public key") from None
    if isinstance(key, rsa.RSAPublicKey | ec.EllipticCurvePublicKey):
        _check_key(purpose, algorithm, key)
        return key
    raise ValueError(f"{purpose}: public key type does not match {algorithm}")


def _check_key(
    purpose: str,
    algorithm: str,
    key: rsa.RSAPrivateKey | rsa.RSAPublicKey | ec.EllipticCurvePrivateKey | ec.EllipticCurvePublicKey,
) -> None:
    if algorithm == "RS256":
        if not isinstance(key, rsa.RSAPrivateKey | rsa.RSAPublicKey):
            raise TypeError(f"{purpose}: RS256 needs an RSA key")
        if key.key_size < MIN_RSA_KEY_BITS:
            raise ValueError(f"{purpose}: RSA keys must be at least {MIN_RSA_KEY_BITS} bits")
        return
    if not isinstance(key, ec.EllipticCurvePrivateKey | ec.EllipticCurvePublicKey):
        raise TypeError(f"{purpose}: ES256 needs an EC key")
    if key.curve.name != "secp256r1":
        raise ValueError(f"{purpose}: ES256 needs a P-256 key")


def _public_der(key: rsa.RSAPublicKey | ec.EllipticCurvePublicKey) -> bytes:
    return key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)


def _key_id(key: rsa.RSAPublicKey | ec.EllipticCurvePublicKey) -> str:
    digest = hashlib.sha256(_public_der(key)).digest()[:16]
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def _public_jwk(
    key: rsa.RSAPublicKey | ec.EllipticCurvePublicKey,
    *,
    algorithm: str,
    kid: str,
) -> dict[str, Any]:
    raw: dict[str, Any] = (
        RSAAlgorithm.to_jwk(key, as_dict=True)
        if isinstance(key, rsa.RSAPublicKey)
        else ECAlgorithm.to_jwk(key, as_dict=True)
    )
    return {**raw, "use": "sig", "alg": algorithm, "kid": kid}
