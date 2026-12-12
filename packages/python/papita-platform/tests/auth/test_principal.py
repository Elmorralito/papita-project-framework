from __future__ import annotations

import dataclasses

import pytest

import papita.auth
from papita.auth.principal import AuthMethod, Principal, new_session_id


def make(**overrides: object) -> Principal:
    values: dict[str, object] = {
        "subject": "user-1",
        "tenant_id": "tenant-a",
        "session_id": "s-1",
        "auth_method": AuthMethod.PASSWORD,
    }
    values.update(overrides)
    return Principal(**values)  # type: ignore[arg-type]


class TestPrincipal:
    def test_fields_and_defaults(self) -> None:
        principal = make()
        assert principal.subject == "user-1"
        assert principal.tenant_id == "tenant-a"
        assert principal.session_id == "s-1"
        assert principal.auth_method is AuthMethod.PASSWORD
        assert principal.scopes is None
        assert principal.email is None
        assert principal.has_tenant

    def test_is_frozen(self) -> None:
        principal = make()
        with pytest.raises(dataclasses.FrozenInstanceError):
            principal.subject = "user-2"  # type: ignore[misc]

    def test_auth_method_coerced_from_string(self) -> None:
        assert make(auth_method="oidc").auth_method is AuthMethod.OIDC
        with pytest.raises(ValueError, match="not a valid AuthMethod"):
            make(auth_method="magic")

    def test_scopes_coerced_to_frozenset(self) -> None:
        principal = make(scopes={"items:read", "items:write"})
        assert principal.scopes == frozenset({"items:read", "items:write"})
        assert isinstance(principal.scopes, frozenset)
        assert make(scopes=frozenset()).scopes == frozenset()

    def test_optional_ids(self) -> None:
        principal = make(tenant_id=None, session_id=None, auth_method=AuthMethod.SERVICE)
        assert not principal.has_tenant
        assert principal.session_id is None

    @pytest.mark.parametrize("subject", ["", "x" * 256])
    def test_subject_validation(self, subject: str) -> None:
        with pytest.raises(ValueError, match="subject"):
            make(subject=subject)

    @pytest.mark.parametrize("field", ["tenant_id", "session_id"])
    @pytest.mark.parametrize("value", ["", "x" * 256])
    def test_id_validation(self, field: str, value: str) -> None:
        with pytest.raises(ValueError, match=field):
            make(**{field: value})

    def test_email_hidden_from_repr(self) -> None:
        principal = make(email="user@example.com")
        assert principal.email == "user@example.com"
        assert "user@example.com" not in repr(principal)

    def test_equality_and_hash(self) -> None:
        assert make() == make()
        assert hash(make(scopes={"items:read"})) == hash(make(scopes={"items:read"}))
        assert make() != make(session_id="s-2")

    def test_auth_method_values(self) -> None:
        assert {method.value for method in AuthMethod} == {"password", "oidc", "api_token", "service"}


def test_new_session_id() -> None:
    first, second = new_session_id(), new_session_id()
    assert first != second
    assert len(first) >= 21
    assert all(char.isalnum() or char in "-_" for char in first)


class TestLazyExports:
    def test_public_names_resolve(self) -> None:
        for name in papita.auth.__all__:
            assert getattr(papita.auth, name) is not None
        assert papita.auth.Principal is Principal
        assert papita.auth.api_tokens.generate is not None

    def test_dir_lists_exports(self) -> None:
        assert dir(papita.auth) == sorted(papita.auth.__all__)

    def test_unknown_name(self) -> None:
        with pytest.raises(AttributeError, match="no attribute"):
            _ = papita.auth.not_a_name  # type: ignore[attr-defined]
