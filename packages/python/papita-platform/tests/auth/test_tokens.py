from __future__ import annotations

import base64
import json
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
import pytest
from pydantic import SecretStr

from papita.auth import tokens as tokens_module
from papita.auth.errors import InvalidTokenError, TokenExpiredError
from papita.auth.principal import AuthMethod
from papita.auth.tokens import KeySpec, TokenService
from papita.core.errors import UnauthorizedError

ISS = "https://api.example.com"
ACCESS_AUD = "api.example.com/access"
SELECTION_AUD = "api.example.com/selection"


def hs_spec(secret: str, audience: str = ACCESS_AUD, **kwargs: Any) -> KeySpec:
    kwargs.setdefault("ttl", timedelta(minutes=15))
    return KeySpec(issuer=ISS, audience=audience, secret=secret, **kwargs)


@pytest.fixture
def secrets_pair(new_secret: Callable[[], str]) -> tuple[str, str]:
    return new_secret(), new_secret()


@pytest.fixture
def service(secrets_pair: tuple[str, str]) -> TokenService:
    access, selection = secrets_pair
    return TokenService(
        {
            "access": hs_spec(access),
            "selection": hs_spec(selection, SELECTION_AUD, ttl=timedelta(minutes=5)),
        }
    )


def forge(secret: str, **overrides: Any) -> str:
    now = int(time.time())
    payload: dict[str, Any] = {
        "iss": ISS,
        "aud": ACCESS_AUD,
        "sub": "user-1",
        "iat": now,
        "nbf": now,
        "exp": now + 300,
        "jti": "jti-1",
        "pur": "access",
    }
    for key, value in overrides.items():
        if value is None:
            payload.pop(key, None)
        else:
            payload[key] = value
    return jwt.encode(payload, secret, algorithm="HS256")


def reason_of(service: TokenService, purpose: str, token: str) -> str:
    with pytest.raises(InvalidTokenError) as info:
        service.verify(purpose, token)
    return info.value.reason


class TestRoundTrip:
    def test_issue_and_verify(self, service: TokenService) -> None:
        issued = service.issue("access", "user-1", claims={"tid": "tenant-a", "sid": "s-1"})
        verified = service.verify("access", issued.token)
        assert verified.subject == "user-1"
        assert verified.purpose == "access"
        assert verified.jti == issued.jti
        assert verified.claim("tid") == "tenant-a"
        assert verified.claim("missing", "d") == "d"
        assert verified.claims["aud"] == ACCESS_AUD
        assert verified.claims["iss"] == ISS
        assert verified.claims["pur"] == "access"
        assert verified.expires_at == issued.expires_at
        assert verified.issued_at == issued.issued_at
        assert issued.expires_in == 900
        with pytest.raises(TypeError):
            verified.claims["tid"] = "tenant-b"  # type: ignore[index]

    def test_jti_is_unique(self, service: TokenService) -> None:
        assert service.issue("access", "u").jti != service.issue("access", "u").jti

    def test_shorter_ttl_and_session_cap(self, service: TokenService) -> None:
        issued = service.issue("access", "u", ttl=timedelta(minutes=1))
        assert issued.expires_in == 60
        cap = datetime.now(UTC) + timedelta(seconds=30)
        capped = service.issue("access", "u", not_after=cap)
        assert capped.expires_at <= cap
        naive_cap = (datetime.now(UTC) + timedelta(minutes=2)).replace(tzinfo=None)
        assert service.issue("access", "u", not_after=naive_cap).expires_in <= 120

    def test_session_cap_in_past(self, service: TokenService) -> None:
        with pytest.raises(TokenExpiredError):
            service.issue("access", "u", not_after=datetime.now(UTC) - timedelta(seconds=1))

    def test_metadata(self, service: TokenService, secrets_pair: tuple[str, str]) -> None:
        assert service.purposes == frozenset({"access", "selection"})
        assert service.spec("selection").audience == SELECTION_AUD
        assert service.spec("access").can_sign
        for secret in secrets_pair:
            assert secret not in repr(service)
            assert secret not in repr(service.spec("access"))
        issued = service.issue("access", "u")
        assert issued.token not in repr(issued)


class TestPurposeIsolation:
    def test_selection_ticket_is_not_an_access_token(self, service: TokenService) -> None:
        ticket = service.issue("selection", "user-1").token
        with pytest.raises(InvalidTokenError):
            service.verify("access", ticket)
        assert service.verify("selection", ticket).subject == "user-1"

    def test_wrong_purpose_claim_with_valid_key(
        self, service: TokenService, secrets_pair: tuple[str, str]
    ) -> None:
        assert reason_of(service, "access", forge(secrets_pair[0], pur="selection")) == "purpose"
        assert reason_of(service, "access", forge(secrets_pair[0], pur=None)) == "purpose"

    def test_audience_and_issuer(self, service: TokenService, secrets_pair: tuple[str, str]) -> None:
        access = secrets_pair[0]
        assert reason_of(service, "access", forge(access, aud=SELECTION_AUD)) == "audience"
        assert reason_of(service, "access", forge(access, aud=[ACCESS_AUD, "other"])) == "audience"
        assert reason_of(service, "access", forge(access, iss="https://other.example.com")) == "issuer"

    def test_shared_audience_rejected(self, new_secret: Callable[[], str]) -> None:
        with pytest.raises(ValueError, match="share an audience"):
            TokenService({"access": hs_spec(new_secret()), "selection": hs_spec(new_secret())})

    def test_shared_secret_rejected(self, new_secret: Callable[[], str]) -> None:
        shared = new_secret()
        with pytest.raises(ValueError, match="share a key"):
            TokenService({"access": hs_spec(shared), "selection": hs_spec(shared, SELECTION_AUD)})
        with pytest.raises(ValueError, match="share a key"):
            TokenService(
                {
                    "access": hs_spec(new_secret(), previous_secrets=(shared,)),
                    "selection": hs_spec(shared, SELECTION_AUD),
                }
            )


class TestRejections:
    @pytest.mark.parametrize("claim", ["exp", "iat", "iss", "aud", "sub", "jti"])
    def test_required_claims(self, service: TokenService, secrets_pair: tuple[str, str], claim: str) -> None:
        with pytest.raises(InvalidTokenError):
            service.verify("access", forge(secrets_pair[0], **{claim: None}))

    def test_bad_subject_and_jti(self, service: TokenService, secrets_pair: tuple[str, str]) -> None:
        access = secrets_pair[0]
        assert reason_of(service, "access", forge(access, sub="x" * 300)) == "subject"
        assert reason_of(service, "access", forge(access, jti="")) == "jti"
        assert reason_of(service, "access", forge(access, jti=7)) == "invalid"

    def test_future_iat(self, service: TokenService, secrets_pair: tuple[str, str]) -> None:
        later = int(time.time()) + 3600
        token = forge(secrets_pair[0], iat=later, nbf=later, exp=later + 60)
        assert reason_of(service, "access", token) == "invalid"

    def test_tampered_signature(self, service: TokenService) -> None:
        token = service.issue("access", "u").token
        head, body, sig = token.split(".")
        flipped = sig[:-2] + ("AA" if sig[-2:] != "AA" else "BB")
        assert reason_of(service, "access", f"{head}.{body}.{flipped}") == "signature"

    def test_tampered_payload(self, service: TokenService) -> None:
        head, body, sig = service.issue("access", "u").token.split(".")
        claims = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
        claims["sub"] = "admin"
        forged = base64.urlsafe_b64encode(json.dumps(claims).encode()).rstrip(b"=").decode()
        assert reason_of(service, "access", f"{head}.{forged}.{sig}") == "signature"

    def test_alg_none(self, service: TokenService) -> None:
        unsigned = jwt.encode(
            {"sub": "u", "aud": ACCESS_AUD, "iss": ISS, "pur": "access"}, key=None, algorithm="none"
        )
        assert reason_of(service, "access", unsigned) == "algorithm"

    @pytest.mark.parametrize("token", ["", "abc", "a.b.c", "x" * 9000])
    def test_malformed(self, service: TokenService, token: str) -> None:
        assert reason_of(service, "access", token) == "malformed"

    def test_non_string(self, service: TokenService) -> None:
        assert reason_of(service, "access", None) == "malformed"  # type: ignore[arg-type]

    def test_errors_are_generic(self, service: TokenService, secrets_pair: tuple[str, str]) -> None:
        token = forge(secrets_pair[1])
        with pytest.raises(InvalidTokenError) as info:
            service.verify("access", token)
        err = info.value
        assert isinstance(err, UnauthorizedError)
        assert err.http_status == 401
        assert token not in str(err)
        assert err.public_message == "The credentials are invalid."
        assert err.details == {}
        assert err.__cause__ is None


class TestExpiry:
    def test_expired(self, secrets_pair: tuple[str, str]) -> None:
        past = datetime.now(UTC) - timedelta(hours=1)
        old = TokenService({"access": hs_spec(secrets_pair[0])}, clock=lambda: past)
        current = TokenService({"access": hs_spec(secrets_pair[0])})
        token = old.issue("access", "u").token
        with pytest.raises(TokenExpiredError) as info:
            current.verify("access", token)
        assert info.value.code == "TOKEN_EXPIRED"

    def test_expired_with_wrong_key_is_not_reported_as_expired(
        self, service: TokenService, new_secret: Callable[[], str]
    ) -> None:
        now = int(time.time())
        token = forge(new_secret(), iat=now - 600, nbf=now - 600, exp=now - 300)
        with pytest.raises(InvalidTokenError) as info:
            service.verify("access", token)
        assert not isinstance(info.value, TokenExpiredError)

    def test_leeway(self, secrets_pair: tuple[str, str]) -> None:
        just_expired = datetime.now(UTC) - timedelta(minutes=15, seconds=10)
        old = TokenService({"access": hs_spec(secrets_pair[0])}, clock=lambda: just_expired)
        lenient = TokenService({"access": hs_spec(secrets_pair[0])}, leeway=timedelta(seconds=60))
        assert lenient.verify("access", old.issue("access", "u").token).subject == "u"

    def test_verify_uses_injected_clock(self, secrets_pair: tuple[str, str]) -> None:
        past = datetime.now(UTC) - timedelta(days=1)
        frozen = TokenService({"access": hs_spec(secrets_pair[0])}, clock=lambda: past)
        token = frozen.issue("access", "u").token
        assert frozen.verify("access", token).subject == "u"
        later = TokenService({"access": hs_spec(secrets_pair[0])}, clock=lambda: past + timedelta(minutes=16))
        with pytest.raises(TokenExpiredError):
            later.verify("access", token)

    def test_injected_clock_rejects_tokens_from_its_future(self, secrets_pair: tuple[str, str]) -> None:
        past = datetime.now(UTC) - timedelta(days=1)
        frozen = TokenService({"access": hs_spec(secrets_pair[0])}, clock=lambda: past)
        current = TokenService({"access": hs_spec(secrets_pair[0])})
        assert reason_of(frozen, "access", current.issue("access", "u").token) == "invalid"

    def test_injected_clock_honours_leeway(self, secrets_pair: tuple[str, str]) -> None:
        issued_at = datetime.now(UTC) - timedelta(days=1)
        token = TokenService({"access": hs_spec(secrets_pair[0])}, clock=lambda: issued_at).issue(
            "access", "u"
        )
        just_after = issued_at + timedelta(minutes=15, seconds=10)
        strict = TokenService({"access": hs_spec(secrets_pair[0])}, clock=lambda: just_after)
        lenient = TokenService(
            {"access": hs_spec(secrets_pair[0])}, clock=lambda: just_after, leeway=timedelta(seconds=60)
        )
        with pytest.raises(TokenExpiredError):
            strict.verify("access", token.token)
        assert lenient.verify("access", token.token).subject == "u"
        early = issued_at - timedelta(seconds=30)
        assert (
            reason_of(
                TokenService({"access": hs_spec(secrets_pair[0])}, clock=lambda: early), "access", token.token
            )
            == "invalid"
        )
        assert (
            TokenService(
                {"access": hs_spec(secrets_pair[0])}, clock=lambda: early, leeway=timedelta(seconds=60)
            )
            .verify("access", token.token)
            .subject
            == "u"
        )

    @pytest.mark.parametrize("claim", ["exp", "iat", "nbf"])
    @pytest.mark.parametrize("value", [float("nan"), float("inf"), 1e300, -1, "9999999999", True])
    def test_time_claims_must_be_finite_numbers(
        self, service: TokenService, secrets_pair: tuple[str, str], claim: str, value: Any
    ) -> None:
        assert reason_of(service, "access", forge(secrets_pair[0], **{claim: value})) == "invalid"

    def test_nbf_is_optional(self, service: TokenService, secrets_pair: tuple[str, str]) -> None:
        assert service.verify("access", forge(secrets_pair[0], nbf=None)).subject == "user-1"

    def test_naive_clock_is_utc(self, secrets_pair: tuple[str, str]) -> None:
        naive = TokenService(
            {"access": hs_spec(secrets_pair[0])}, clock=lambda: datetime.now(UTC).replace(tzinfo=None)
        )
        assert naive.verify("access", naive.issue("access", "u").token).subject == "u"


class TestIssueValidation:
    def test_unknown_purpose(self, service: TokenService) -> None:
        with pytest.raises(ValueError, match="unknown token purpose"):
            service.issue("refresh", "u")
        with pytest.raises(ValueError, match="unknown token purpose"):
            service.verify("refresh", "a.b.c")

    @pytest.mark.parametrize("claim", ["sub", "aud", "iss", "exp", "jti", "pur", "nbf", "iat"])
    def test_reserved_claims(self, service: TokenService, claim: str) -> None:
        with pytest.raises(ValueError, match="reserved"):
            service.issue("access", "u", claims={claim: "x"})

    @pytest.mark.parametrize("ttl", [timedelta(0), timedelta(seconds=-1), timedelta(hours=1)])
    def test_ttl_bounds(self, service: TokenService, ttl: timedelta) -> None:
        with pytest.raises(ValueError, match="ttl"):
            service.issue("access", "u", ttl=ttl)

    @pytest.mark.parametrize("subject", ["", "x" * 256, 5])
    def test_subject(self, service: TokenService, subject: Any) -> None:
        with pytest.raises(ValueError, match="subject"):
            service.issue("access", subject)


class TestConfiguration:
    @pytest.mark.parametrize("algorithm", ["none", "HS512", "RS512", "PS256", "hs256"])
    def test_algorithm_allowlist(self, new_secret: Callable[[], str], algorithm: str) -> None:
        with pytest.raises(ValueError, match="algorithm"):
            hs_spec(new_secret(), algorithm=algorithm)

    def test_hs_secret_strength(self) -> None:
        for bad in (None, "short", "a" * 40, "change-me-" + "q1w2e3r4t5" * 4):
            with pytest.raises(ValueError):
                hs_spec(bad)  # type: ignore[arg-type]

    def test_secretstr_accepted(self, new_secret: Callable[[], str]) -> None:
        spec = hs_spec(SecretStr(new_secret()))  # type: ignore[arg-type]
        service = TokenService({"access": spec})
        assert service.verify("access", service.issue("access", "u").token).subject == "u"

    def test_basic_fields(self, new_secret: Callable[[], str]) -> None:
        with pytest.raises(ValueError, match="issuer and audience"):
            KeySpec(issuer=" ", audience=ACCESS_AUD, ttl=timedelta(minutes=1), secret=new_secret())
        with pytest.raises(ValueError, match="ttl"):
            hs_spec(new_secret(), ttl=timedelta(0))

    def test_hs_rejects_asymmetric_material(self, new_secret: Callable[[], str], rsa_pair: Any) -> None:
        with pytest.raises(ValueError, match="secret' only"):
            hs_spec(new_secret(), public_key=rsa_pair.public_pem)

    def test_service_arguments(self, new_secret: Callable[[], str]) -> None:
        with pytest.raises(ValueError, match="at least one"):
            TokenService({})
        with pytest.raises(ValueError, match="invalid token purpose"):
            TokenService({"Access!": hs_spec(new_secret())})
        with pytest.raises(TypeError):
            TokenService({"access": object()})  # type: ignore[dict-item]
        with pytest.raises(ValueError, match="leeway"):
            TokenService({"access": hs_spec(new_secret())}, leeway=timedelta(minutes=10))


class TestRotation:
    def test_previous_secret_still_verifies(self, new_secret: Callable[[], str]) -> None:
        old_secret, new = new_secret(), new_secret()
        before = TokenService({"access": hs_spec(old_secret)})
        after = TokenService({"access": hs_spec(new, previous_secrets=(old_secret,))})
        old_token = before.issue("access", "u").token
        assert after.verify("access", old_token).subject == "u"
        new_token = after.issue("access", "u").token
        with pytest.raises(InvalidTokenError):
            before.verify("access", new_token)


def rs_spec(**kwargs: Any) -> KeySpec:
    kwargs.setdefault("algorithm", "RS256")
    return KeySpec(issuer=ISS, audience=ACCESS_AUD, ttl=timedelta(minutes=5), **kwargs)


class TestAsymmetric:
    def test_rs256_roundtrip_and_verify_only(self, rsa_pair: Any) -> None:
        signer = TokenService({"access": rs_spec(private_key=rsa_pair.private_pem)})
        verifier = TokenService({"access": rs_spec(public_key=rsa_pair.public_pem.decode())})
        token = signer.issue("access", "u").token
        assert jwt.get_unverified_header(token)["alg"] == "RS256"
        assert verifier.verify("access", token).subject == "u"
        assert not verifier.spec("access").can_sign
        with pytest.raises(ValueError, match="verify-only"):
            verifier.issue("access", "u")

    def test_es256_roundtrip(self, ec_pair: Any) -> None:
        service = TokenService(
            {
                "access": rs_spec(
                    algorithm="ES256", private_key=ec_pair.private_pem, public_key=ec_pair.public_pem
                )
            }
        )
        assert service.verify("access", service.issue("access", "u").token).subject == "u"

    def test_algorithm_confusion(self, rsa_pair: Any, new_secret: Callable[[], str]) -> None:
        verifier = TokenService({"access": rs_spec(public_key=rsa_pair.public_pem)})
        hs_token = forge(new_secret())
        assert reason_of(verifier, "access", hs_token) == "algorithm"

    def test_previous_public_key(self, rsa_pair: Any, rsa_pair_2: Any) -> None:
        old = TokenService({"access": rs_spec(private_key=rsa_pair.private_pem)})
        rotated = TokenService(
            {
                "access": rs_spec(
                    private_key=rsa_pair_2.private_pem, previous_public_keys=(rsa_pair.public_pem,)
                )
            }
        )
        assert rotated.verify("access", old.issue("access", "u").token).subject == "u"

    def test_rsa_key_validation(
        self,
        new_secret: Callable[[], str],
        rsa_pair: Any,
        rsa_pair_2: Any,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        with pytest.raises(ValueError, match="needs private_key"):
            rs_spec()
        with pytest.raises(ValueError, match="only for HS256"):
            rs_spec(secret=new_secret(), public_key=rsa_pair.public_pem)
        with pytest.raises(ValueError, match="does not match"):
            TokenService(
                {"access": rs_spec(private_key=rsa_pair.private_pem, public_key=rsa_pair_2.public_pem)}
            )
        monkeypatch.setattr(tokens_module, "MIN_RSA_KEY_BITS", 3072)
        with pytest.raises(ValueError, match="3072"):
            TokenService({"access": rs_spec(private_key=rsa_pair.private_pem)})

    def test_key_type_validation(self, rsa_pair: Any, ec_pair: Any, ec_pair_p384: Any) -> None:
        with pytest.raises(TypeError, match="RSA"):
            TokenService({"access": rs_spec(public_key=ec_pair.public_pem)})
        with pytest.raises(TypeError, match="EC key"):
            TokenService({"access": rs_spec(algorithm="ES256", private_key=rsa_pair.private_pem)})
        with pytest.raises(ValueError, match="P-256"):
            TokenService({"access": rs_spec(algorithm="ES256", public_key=ec_pair_p384.public_pem)})
        with pytest.raises(ValueError, match="PEM private key"):
            TokenService({"access": rs_spec(private_key=b"not a key")})
        with pytest.raises(ValueError, match="PEM public key"):
            TokenService({"access": rs_spec(public_key="not a key")})

    def test_shared_public_key_rejected(self, rsa_pair: Any) -> None:
        with pytest.raises(ValueError, match="share a key"):
            TokenService(
                {
                    "access": rs_spec(public_key=rsa_pair.public_pem),
                    "selection": KeySpec(
                        issuer=ISS,
                        audience=SELECTION_AUD,
                        ttl=timedelta(minutes=5),
                        algorithm="RS256",
                        private_key=rsa_pair.private_pem,
                    ),
                }
            )


class TestPrincipalMapping:
    def test_to_principal(self, service: TokenService) -> None:
        issued = service.issue(
            "access",
            "user-1",
            claims={"tid": "tenant-a", "sid": "s-1", "email": "user@example.com", "scope": "items:read"},
        )
        principal = service.verify("access", issued.token).to_principal(
            auth_method=AuthMethod.PASSWORD, scopes_claim="scope"
        )
        assert principal.subject == "user-1"
        assert principal.tenant_id == "tenant-a"
        assert principal.session_id == "s-1"
        assert principal.email == "user@example.com"
        assert principal.scopes == frozenset({"items:read"})
        assert principal.auth_method is AuthMethod.PASSWORD

    def test_scope_list_and_absent_claims(self, service: TokenService) -> None:
        verified = service.verify("access", service.issue("access", "u", claims={"scp": ["a:read"]}).token)
        principal = verified.to_principal(
            auth_method=AuthMethod.API_TOKEN, scopes_claim="scp", email_claim=None
        )
        assert principal.scopes == frozenset({"a:read"})
        assert principal.tenant_id is None
        assert principal.session_id is None
        bare = verified.to_principal(auth_method=AuthMethod.OIDC, scopes_claim="nope")
        assert bare.scopes is None

    def test_roles_claim_is_ignored(self, service: TokenService) -> None:
        verified = service.verify("access", service.issue("access", "u", claims={"roles": ["admin"]}).token)
        principal = verified.to_principal(auth_method=AuthMethod.PASSWORD)
        assert not hasattr(principal, "roles")

    @pytest.mark.parametrize("claims", [{"tid": 5}, {"scp": 5}, {"scp": [1]}, {"tid": ""}])
    def test_bad_claim_types(self, service: TokenService, claims: dict[str, Any]) -> None:
        verified = service.verify("access", service.issue("access", "u", claims=claims).token)
        with pytest.raises(InvalidTokenError) as info:
            verified.to_principal(auth_method=AuthMethod.PASSWORD, scopes_claim="scp")
        assert info.value.reason == "claims"


class TestPublicJwks:
    def test_asymmetric_tokens_carry_kid_and_verify_via_exported_jwks(
        self,
        ec_pair: Any,
        rsa_pair: Any,
        rsa_pair_2: Any,
        new_secret: Callable[[], str],
    ) -> None:
        service = TokenService(
            {
                "sso": hs_spec(new_secret(), "api.example.com/sso"),
                "channel": KeySpec(
                    issuer=ISS,
                    audience="papita.channel",
                    ttl=timedelta(minutes=15),
                    algorithm="ES256",
                    private_key=ec_pair.private_pem,
                ),
                "app_id": KeySpec(
                    issuer=ISS,
                    audience="app.example.com",
                    ttl=timedelta(minutes=5),
                    algorithm="RS256",
                    private_key=rsa_pair_2.private_pem,
                    previous_public_keys=(rsa_pair.public_pem,),
                ),
            }
        )
        hs_token = service.issue("sso", "u-1").token
        assert "kid" not in jwt.get_unverified_header(hs_token)

        channel_token = service.issue(
            "channel",
            "principal-1",
            claims={"app": "piggies-vetpharma", "zone": "public"},
        ).token
        channel_header = jwt.get_unverified_header(channel_token)
        assert isinstance(channel_header.get("kid"), str)

        old_app_service = TokenService(
            {
                "app_id": KeySpec(
                    issuer=ISS,
                    audience="app.example.com",
                    ttl=timedelta(minutes=5),
                    algorithm="RS256",
                    private_key=rsa_pair.private_pem,
                )
            }
        )
        old_app_token = old_app_service.issue("app_id", "principal-1").token

        jwks = service.public_jwks()
        assert len(jwks["keys"]) == 3
        jwk_set = jwt.PyJWKSet.from_dict(jwks)

        channel_jwk = jwk_set[channel_header["kid"]]
        decoded_channel = jwt.decode(
            channel_token,
            channel_jwk.key,
            algorithms=["ES256"],
            audience="papita.channel",
            issuer=ISS,
        )
        assert decoded_channel["app"] == "piggies-vetpharma"
        assert decoded_channel["zone"] == "public"
        assert decoded_channel["pur"] == "channel"

        old_header = jwt.get_unverified_header(old_app_token)
        old_jwk = jwk_set[old_header["kid"]]
        decoded_old = jwt.decode(
            old_app_token,
            old_jwk.key,
            algorithms=["RS256"],
            audience="app.example.com",
            issuer=ISS,
        )
        assert decoded_old["sub"] == "principal-1"

        channel_only = service.public_jwks("channel")
        assert [k["kid"] for k in channel_only["keys"]] == [channel_header["kid"]]
        assert channel_only["keys"][0]["use"] == "sig"
        assert channel_only["keys"][0]["alg"] == "ES256"

    def test_public_jwks_rejects_explicit_hs256_or_unknown_purpose(
        self, service: TokenService
    ) -> None:
        assert service.public_jwks() == {"keys": []}
        with pytest.raises(ValueError, match="HS256"):
            service.public_jwks("access")
        with pytest.raises(ValueError, match="unknown token purpose"):
            service.public_jwks("missing")

