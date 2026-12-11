from __future__ import annotations

import base64
import hashlib
import secrets
import time
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs, urlsplit

import jwt
import pytest

from papita.auth.errors import IdentityRejectedError
from papita.auth.oidc import (
    OidcIdTokenVerifier,
    OidcProviderConfig,
    pkce_challenge,
    pkce_pair,
    random_state,
    states_match,
)
from papita.core.errors import ServiceUnavailableError

ISSUER = "https://idp.example.com"
CLIENT = "client-a"
JWKS = "https://idp.example.com/.well-known/jwks.json"


class FakeJwks:
    def __init__(self, key: Any = None, error: Exception | None = None) -> None:
        self.key = key
        self.error = error
        self.calls = 0

    def get_signing_key_from_jwt(self, token: str) -> Any:
        self.calls += 1
        if self.error is not None:
            raise self.error
        return SimpleNamespace(key=self.key)


def id_token(private_key: Any, algorithm: str = "RS256", **overrides: Any) -> str:
    now = int(time.time())
    claims: dict[str, Any] = {
        "iss": ISSUER,
        "aud": CLIENT,
        "sub": "subject-1",
        "iat": now,
        "exp": now + 300,
        "email": " User@Example.com ",
        "email_verified": True,
        "given_name": "Ada",
        "family_name": "Example",
        "nonce": "n-123",
    }
    for key, value in overrides.items():
        if value is None:
            claims.pop(key, None)
        else:
            claims[key] = value
    return jwt.encode(claims, private_key, algorithm=algorithm, headers={"kid": "k1"})


@pytest.fixture
def verifier(rsa_pair: Any) -> OidcIdTokenVerifier:
    return OidcIdTokenVerifier(ISSUER, CLIENT, JWKS, jwks_client=FakeJwks(rsa_pair.private_key.public_key()))


def rejected(verifier: OidcIdTokenVerifier, token: str, **kwargs: Any) -> str:
    with pytest.raises(IdentityRejectedError) as info:
        verifier.verify(token, **kwargs)
    assert info.value.http_status == 401
    assert str(info.value) == "The identity could not be verified."
    return info.value.reason


class TestVerifier:
    def test_valid(self, verifier: OidcIdTokenVerifier, rsa_pair: Any) -> None:
        identity = verifier.verify(id_token(rsa_pair.private_key), nonce="n-123")
        assert identity.issuer == ISSUER
        assert identity.subject == "subject-1"
        assert identity.email == "user@example.com"
        assert identity.email_verified is True
        assert identity.name == "Ada Example"
        assert identity.claims["aud"] == CLIENT
        assert "user@" not in repr(identity)
        assert "Ada" not in repr(identity)
        assert verifier.issuer == ISSUER
        assert "client-a" not in repr(verifier)
        with pytest.raises(TypeError):
            identity.claims["sub"] = "x"  # type: ignore[index]

    def test_nonce(self, verifier: OidcIdTokenVerifier, rsa_pair: Any) -> None:
        token = id_token(rsa_pair.private_key)
        assert rejected(verifier, token, nonce="other") == "nonce"
        assert rejected(verifier, id_token(rsa_pair.private_key, nonce=None), nonce="n-123") == "nonce"
        assert rejected(verifier, id_token(rsa_pair.private_key, nonce=""), nonce="") == "nonce"
        assert rejected(verifier, token, nonce="") == "nonce"
        assert verifier.verify(token).subject == "subject-1"

    @pytest.mark.parametrize(
        ("overrides", "reason"),
        [
            ({"aud": "client-b"}, "audience"),
            ({"iss": "https://evil.example.com"}, "issuer"),
            ({"iss": ISSUER + "/"}, "issuer"),
            ({"exp": int(time.time()) - 120}, "expired"),
            ({"sub": None}, "invalid"),
            ({"iat": None}, "invalid"),
            ({"sub": "x" * 300}, "subject"),
            ({"sub": "  "}, "subject"),
            ({"sub": " subject-1"}, "subject"),
            ({"sub": "subject-1 "}, "subject"),
            ({"sub": "subject-1\n"}, "subject"),
            ({"email_verified": False}, "unverified_email"),
            ({"email_verified": "false"}, "unverified_email"),
            ({"email": None}, "unverified_email"),
            ({"email": "not-an-email"}, "unverified_email"),
            ({"email": "a@b@c"}, "unverified_email"),
            ({"aud": [CLIENT, "client-b"]}, "authorized_party"),
            ({"azp": "client-b"}, "authorized_party"),
        ],
    )
    def test_rejections(
        self, verifier: OidcIdTokenVerifier, rsa_pair: Any, overrides: dict[str, Any], reason: str
    ) -> None:
        assert rejected(verifier, id_token(rsa_pair.private_key, **overrides)) == reason

    def test_multi_audience_with_azp(self, verifier: OidcIdTokenVerifier, rsa_pair: Any) -> None:
        token = id_token(rsa_pair.private_key, aud=[CLIENT, "client-b"], azp=CLIENT)
        assert verifier.verify(token).subject == "subject-1"

    def test_string_email_verified(self, verifier: OidcIdTokenVerifier, rsa_pair: Any) -> None:
        assert verifier.verify(id_token(rsa_pair.private_key, email_verified="True")).email_verified

    def test_email_optional(self, rsa_pair: Any) -> None:
        lax = OidcIdTokenVerifier(
            ISSUER,
            [CLIENT, "client-b"],
            JWKS,
            require_email_verified=False,
            jwks_client=FakeJwks(rsa_pair.private_key.public_key()),
        )
        identity = lax.verify(
            id_token(rsa_pair.private_key, email=None, email_verified=None, given_name=None, family_name=None)
        )
        assert identity.email is None
        assert identity.email_verified is False
        assert identity.name is None
        named = lax.verify(id_token(rsa_pair.private_key, aud="client-b", preferred_username=" ada "))
        assert named.name == "ada"

    def test_expected_claims(self, rsa_pair: Any) -> None:
        strict = OidcIdTokenVerifier(
            ISSUER,
            CLIENT,
            JWKS,
            jwks_client=FakeJwks(rsa_pair.private_key.public_key()),
            expected_claims={"token_use": "id"},
        )
        assert strict.verify(id_token(rsa_pair.private_key, token_use="id")).subject == "subject-1"
        assert rejected(strict, id_token(rsa_pair.private_key, token_use="access")) == "claim_mismatch"
        assert rejected(strict, id_token(rsa_pair.private_key)) == "claim_mismatch"

    def test_algorithms(self, verifier: OidcIdTokenVerifier, ec_pair: Any) -> None:
        hs = jwt.encode({"sub": "s"}, secrets.token_urlsafe(48), algorithm="HS256")
        assert rejected(verifier, hs) == "algorithm"
        assert rejected(verifier, id_token(ec_pair.private_key, algorithm="ES256")) == "algorithm"
        unsigned = jwt.encode({"sub": "s"}, key=None, algorithm="none")
        assert rejected(verifier, unsigned) == "algorithm"

    def test_es256_when_allowed(self, ec_pair: Any) -> None:
        ec_verifier = OidcIdTokenVerifier(
            ISSUER,
            CLIENT,
            JWKS,
            algorithms=("ES256",),
            jwks_client=FakeJwks(ec_pair.private_key.public_key()),
        )
        assert ec_verifier.verify(id_token(ec_pair.private_key, algorithm="ES256")).subject == "subject-1"

    def test_wrong_signing_key(self, verifier: OidcIdTokenVerifier, rsa_pair_2: Any) -> None:
        assert rejected(verifier, id_token(rsa_pair_2.private_key)) == "invalid"

    @pytest.mark.parametrize("token", ["", "   ", "not-a-jwt", "x" * 20_000])
    def test_malformed(self, verifier: OidcIdTokenVerifier, token: str) -> None:
        assert rejected(verifier, token) == "malformed"

    def test_jwks_failures(self, rsa_pair: Any) -> None:
        token = id_token(rsa_pair.private_key)
        down = OidcIdTokenVerifier(
            ISSUER, CLIENT, JWKS, jwks_client=FakeJwks(error=jwt.PyJWKClientConnectionError("down"))
        )
        with pytest.raises(ServiceUnavailableError):
            down.verify(token)
        unknown_kid = OidcIdTokenVerifier(
            ISSUER, CLIENT, JWKS, jwks_client=FakeJwks(error=jwt.PyJWKClientError("no matching kid"))
        )
        assert rejected(unknown_kid, token) == "signing_key"

    def test_real_jwks_client_without_network(self, rsa_pair: Any, monkeypatch: pytest.MonkeyPatch) -> None:
        default = OidcIdTokenVerifier(ISSUER, CLIENT, JWKS)
        assert isinstance(default._jwks, jwt.PyJWKClient)
        client = jwt.PyJWKClient(JWKS, cache_keys=True)
        jwk = jwt.algorithms.RSAAlgorithm.to_jwk(rsa_pair.private_key.public_key(), as_dict=True)
        jwk.update({"kid": "k1", "use": "sig", "alg": "RS256"})
        monkeypatch.setattr(client, "fetch_data", lambda: {"keys": [jwk]})
        verifier = OidcIdTokenVerifier(ISSUER, CLIENT, JWKS, jwks_client=client)
        assert verifier.verify(id_token(rsa_pair.private_key)).subject == "subject-1"

    @pytest.mark.parametrize(
        "kwargs",
        [
            {"issuer": "http://idp.example.com"},
            {"issuer": "https://user:pw@idp.example.com"},
            {"jwks_url": "http://idp.example.com/jwks"},
            {"audience": ""},
            {"audience": []},
            {"algorithms": ("HS256",)},
            {"algorithms": ("none",)},
            {"algorithms": ()},
            {"leeway": 3600},
        ],
    )
    def test_configuration(self, kwargs: dict[str, Any]) -> None:
        params: dict[str, Any] = {"issuer": ISSUER, "audience": CLIENT, "jwks_url": JWKS, **kwargs}
        with pytest.raises(ValueError):
            OidcIdTokenVerifier(
                params.pop("issuer"), params.pop("audience"), params.pop("jwks_url"), **params
            )

    def test_loopback_http_allowed(self) -> None:
        assert OidcIdTokenVerifier("http://localhost:8080", CLIENT, "http://127.0.0.1:8080/jwks").issuer


def provider(**overrides: Any) -> OidcProviderConfig:
    fields: dict[str, Any] = {
        "issuer": ISSUER,
        "client_id": CLIENT,
        "authorization_endpoint": "https://idp.example.com/oauth2/authorize",
        "token_endpoint": "https://idp.example.com/oauth2/token",
        "jwks_uri": JWKS,
        "redirect_uri": "https://app.example.com/auth/callback",
        **overrides,
    }
    return OidcProviderConfig(**fields)


class TestProviderConfig:
    def test_authorization_url(self) -> None:
        pair = pkce_pair()
        url = provider().authorization_url(
            state="st", code_challenge=pair.challenge, nonce="nn", extra_params={"prompt": "select_account"}
        )
        parts = urlsplit(url)
        query = {k: v[0] for k, v in parse_qs(parts.query).items()}
        assert parts.netloc == "idp.example.com"
        assert query == {
            "client_id": CLIENT,
            "redirect_uri": "https://app.example.com/auth/callback",
            "response_type": "code",
            "scope": "openid email",
            "state": "st",
            "nonce": "nn",
            "code_challenge": pair.challenge,
            "code_challenge_method": "S256",
            "prompt": "select_account",
        }

    def test_authorization_url_guards(self) -> None:
        config = provider(authorization_endpoint="https://idp.example.com/authorize?tenant=acme")
        assert "?tenant=acme&client_id=" in config.authorization_url(state="s", code_challenge="c")
        with pytest.raises(ValueError, match="override"):
            config.authorization_url(
                state="s", code_challenge="c", extra_params={"redirect_uri": "https://x"}
            )
        with pytest.raises(ValueError, match="required"):
            config.authorization_url(state="", code_challenge="c")

    @pytest.mark.parametrize(
        "overrides",
        [
            {"token_endpoint": "http://idp.example.com/token"},
            {"jwks_uri": "https://idp.example.com/jwks#frag"},
            {"redirect_uri": "https://app.example.com/cb?next=/"},
            {"redirect_uri": "http://app.example.com/cb"},
            {"client_id": " "},
            {"scopes": ("email",)},
            {"scopes": ("openid", "")},
        ],
    )
    def test_validation(self, overrides: dict[str, Any]) -> None:
        with pytest.raises(ValueError):
            provider(**overrides)

    @pytest.mark.parametrize("algorithms", [("HS256",), ("none",), ("RS256", "HS256"), ()])
    def test_algorithms_must_be_asymmetric(self, algorithms: tuple[str, ...]) -> None:
        with pytest.raises(ValueError, match="algorithms"):
            provider(algorithms=algorithms)

    def test_asymmetric_algorithms_accepted(self) -> None:
        assert provider(algorithms=["ES256", "RS256"]).algorithms == ("ES256", "RS256")

    @pytest.mark.parametrize("issuer", [ISSUER + "?tenant=a", ISSUER + "/?", ISSUER + "#frag"])
    def test_issuer_without_query_or_fragment(self, issuer: str) -> None:
        with pytest.raises(ValueError, match="issuer"):
            provider(issuer=issuer)

    def test_from_discovery(self) -> None:
        document = {
            "issuer": ISSUER,
            "authorization_endpoint": "https://idp.example.com/authorize",
            "token_endpoint": "https://idp.example.com/token",
            "jwks_uri": JWKS,
            "id_token_signing_alg_values_supported": ["HS256", "RS256", "ES256"],
        }
        config = OidcProviderConfig.from_discovery(
            document,
            client_id=CLIENT,
            redirect_uri="https://app.example.com/cb",
            scopes=["openid", "email", "profile"],
            expected_issuer=ISSUER,
        )
        assert config.algorithms == ("RS256", "ES256")
        assert config.scopes == ("openid", "email", "profile")
        verifier = config.id_token_verifier(jwks_client=FakeJwks())
        assert verifier.issuer == ISSUER
        defaults = OidcProviderConfig.from_discovery(
            {k: v for k, v in document.items() if not k.startswith("id_token")},
            client_id=CLIENT,
            redirect_uri="https://app.example.com/cb",
            expected_issuer=ISSUER,
        )
        assert defaults.algorithms == ("RS256",)

    def test_from_discovery_requires_expected_issuer(self) -> None:
        document = {
            "issuer": ISSUER,
            "authorization_endpoint": ISSUER + "/a",
            "token_endpoint": ISSUER + "/t",
            "jwks_uri": JWKS,
        }
        with pytest.raises(TypeError, match="expected_issuer"):
            OidcProviderConfig.from_discovery(  # type: ignore[call-arg]
                document, client_id=CLIENT, redirect_uri="https://app.example.com/cb"
            )
        with pytest.raises(ValueError, match="expected_issuer"):
            OidcProviderConfig.from_discovery(
                document,
                client_id=CLIENT,
                redirect_uri="https://app.example.com/cb",
                expected_issuer=None,  # type: ignore[arg-type]
            )
        with pytest.raises(ValueError, match="expected_issuer"):
            OidcProviderConfig.from_discovery(
                document,
                client_id=CLIENT,
                redirect_uri="https://app.example.com/cb",
                expected_issuer=ISSUER + "/",
            )

    def test_from_discovery_errors(self) -> None:
        base = {"issuer": ISSUER, "authorization_endpoint": ISSUER + "/a", "token_endpoint": ISSUER + "/t"}
        with pytest.raises(ValueError, match="jwks_uri"):
            OidcProviderConfig.from_discovery(
                base, client_id=CLIENT, redirect_uri="https://app.example.com/cb", expected_issuer=ISSUER
            )
        full = {**base, "jwks_uri": JWKS}
        with pytest.raises(ValueError, match="expected_issuer"):
            OidcProviderConfig.from_discovery(
                full,
                client_id=CLIENT,
                redirect_uri="https://app.example.com/cb",
                expected_issuer=ISSUER + "/x",
            )
        with pytest.raises(ValueError, match="asymmetric"):
            OidcProviderConfig.from_discovery(
                {**full, "id_token_signing_alg_values_supported": ["HS256"]},
                client_id=CLIENT,
                redirect_uri="https://app.example.com/cb",
                expected_issuer=ISSUER,
            )


class TestPkce:
    def test_pair(self) -> None:
        pair = pkce_pair()
        verifier, challenge = pair
        assert 43 <= len(verifier) <= 128
        expected = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        assert challenge == expected == pkce_challenge(verifier)
        assert pkce_pair().verifier != verifier

    @pytest.mark.parametrize("bad", ["short", "x" * 129, "a" * 42 + "!", "a" * 43 + " "])
    def test_bad_verifier(self, bad: str) -> None:
        with pytest.raises(ValueError):
            pkce_challenge(bad)

    def test_state(self) -> None:
        state = random_state()
        assert len(state) >= 43
        assert random_state() != state
        with pytest.raises(ValueError):
            random_state(8)
        assert states_match(state, state)
        assert not states_match(state, random_state())
        assert not states_match(None, state)
        assert not states_match(state, "")
