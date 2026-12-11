from __future__ import annotations

import dataclasses
import io
import secrets
import stat
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr

from papita.mcp import (
    ApprovalGrant,
    ApprovalRefusedError,
    ApprovalSecretError,
    FileNonceStore,
    GrantExpiredError,
    GrantInvalidError,
    GrantReplayedError,
    InMemoryNonceStore,
    Plan,
    PlanExpiredError,
    PlanStore,
    PlanTamperedError,
    PreconditionFailedError,
    approve_cli,
    render_plan,
    verify_grant,
)
from papita.mcp import approval as approval_mod
from papita.mcp._canonical import canonical_json, sha256_hex


class Clock:
    def __init__(self, now: float = 2_000_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def secret() -> str:
    return secrets.token_urlsafe(32)


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def plan(clock: Clock) -> Plan:
    store = PlanStore(clock=clock, default_ttl=timedelta(minutes=30))
    return store.create(
        "delete_volume",
        {"target": "vol-1", "password": secrets.token_hex(8)},
        diff=["- volume vol-1 (20 GiB)"],
        precondition="rev-1",
    )


def _typer(text: str, prompts: list[str] | None = None) -> Callable[[str], str]:
    def answer(prompt: str) -> str:
        if prompts is not None:
            prompts.append(prompt)
        return text

    return answer


def _approve(plan: Plan, secret: Any, clock: Clock, **kwargs: Any) -> ApprovalGrant:
    options: dict[str, Any] = {
        "approver": "operator-1",
        "input": _typer(plan.digest[:8]),
        "output": io.StringIO(),
        "isatty": lambda: True,
        "clock": clock,
    }
    options.update(kwargs)
    return approve_cli(plan, secret=secret, **options)


class TestApproveCli:
    def test_refuses_without_tty(self, plan: Plan, secret: str, clock: Clock) -> None:
        prompts: list[str] = []
        with pytest.raises(ApprovalRefusedError):
            _approve(plan, secret, clock, isatty=lambda: False, input=_typer("x", prompts))
        assert prompts == []

    def test_default_tty_check_refuses_under_pytest(self, plan: Plan, secret: str, clock: Clock) -> None:
        with pytest.raises(ApprovalRefusedError):
            approve_cli(plan, secret=secret, approver="op", output=io.StringIO(), clock=clock)

    @pytest.mark.parametrize(
        "weak",
        [None, "", "short", "a" * 40, "change-me-" + "x" * 30, b"\x01" * 40, b"short", 12345],
    )
    def test_weak_secret_fails_closed(self, plan: Plan, clock: Clock, weak: Any) -> None:
        with pytest.raises(ApprovalSecretError):
            _approve(plan, weak, clock)

    def test_secret_forms(self, plan: Plan, secret: str, clock: Clock) -> None:
        assert _approve(plan, SecretStr(secret), clock).plan_id == plan.id
        assert _approve(plan, secrets.token_bytes(32), clock).plan_id == plan.id

    def test_wrong_prefix_refuses(self, plan: Plan, secret: str, clock: Clock) -> None:
        wrong = "0" * 8 if not plan.digest.startswith("0" * 8) else "f" * 8
        with pytest.raises(ApprovalRefusedError):
            _approve(plan, secret, clock, input=_typer(wrong))
        with pytest.raises(ApprovalRefusedError):
            _approve(plan, secret, clock, input=_typer(plan.digest[:7]))

    def test_prefix_is_trimmed_and_case_insensitive(self, plan: Plan, secret: str, clock: Clock) -> None:
        prompts: list[str] = []
        out = io.StringIO()
        grant = _approve(
            plan,
            secret,
            clock,
            input=_typer(f"  {plan.digest[:12].upper()} \n", prompts),
            prefix_length=12,
            output=out,
        )
        assert "first 12 characters" in prompts[0]
        assert grant.approver == "operator-1"
        assert grant.plan_digest == plan.digest
        assert len(grant.nonce) == 32
        assert "Approved" in out.getvalue()

    @pytest.mark.parametrize("exc", [EOFError, KeyboardInterrupt])
    def test_aborted_input_refuses(
        self, plan: Plan, secret: str, clock: Clock, exc: type[BaseException]
    ) -> None:
        def boom(_: str) -> str:
            raise exc

        with pytest.raises(ApprovalRefusedError):
            _approve(plan, secret, clock, input=boom)

    def test_bounds_on_prefix_and_ttl(self, plan: Plan, secret: str, clock: Clock) -> None:
        with pytest.raises(ValueError):
            _approve(plan, secret, clock, prefix_length=5)
        with pytest.raises(ValueError):
            _approve(plan, secret, clock, ttl=timedelta(hours=2))
        with pytest.raises(ValueError):
            _approve(plan, secret, clock, ttl=timedelta(0))

    def test_grant_expiry_is_min_of_ttl_and_plan(self, plan: Plan, secret: str, clock: Clock) -> None:
        short = _approve(plan, secret, clock, ttl=timedelta(minutes=5))
        assert short.issued_at == int(clock.now)
        assert short.expires_at == int(clock.now) + 300
        long = _approve(plan, secret, clock, ttl=timedelta(hours=1))
        assert long.expires_at == plan.expires_at

    def test_refuses_expired_or_tampered_plan(self, plan: Plan, secret: str, clock: Clock) -> None:
        with pytest.raises(PlanTamperedError):
            _approve(dataclasses.replace(plan, diff=("- nothing",)), secret, clock)
        clock.now = plan.expires_at
        with pytest.raises(PlanExpiredError):
            _approve(plan, secret, clock)

    def test_approver_validation_and_default(
        self, plan: Plan, secret: str, clock: Clock, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        with pytest.raises(ApprovalRefusedError):
            _approve(plan, secret, clock, approver="bad name\n")

        def no_user() -> str:
            raise OSError("no user")

        monkeypatch.setattr(approval_mod.getpass, "getuser", no_user)
        assert _approve(plan, secret, clock, approver=None).approver == "operator"

    def test_render_plan_redacts_and_escapes(self, clock: Clock) -> None:
        pw = secrets.token_hex(8)
        plan = PlanStore(clock=clock).create(
            "delete_volume", {"password": pw, "note": "evil\x1b[2J"}, diff=["line\x07"]
        )
        text = render_plan(plan)
        assert pw not in text
        assert "[REDACTED]" in text
        assert "\x1b" not in text
        assert "\x07" not in text
        assert "\\x07" in text
        assert plan.digest in text
        assert "precondition: (none)" in text


class TestVerifyGrant:
    def test_single_use(self, plan: Plan, secret: str, clock: Clock) -> None:
        grant = _approve(plan, secret, clock)
        store = InMemoryNonceStore(clock=clock)
        assert (
            verify_grant(plan, grant, secret=secret, nonce_store=store, precondition="rev-1", clock=clock)
            == grant
        )
        with pytest.raises(GrantReplayedError):
            verify_grant(plan, grant, secret=secret, nonce_store=store, precondition="rev-1", clock=clock)

    def test_omitted_precondition_fails_closed(self, plan: Plan, secret: str, clock: Clock) -> None:
        grant = _approve(plan, secret, clock)
        store = InMemoryNonceStore(clock=clock)
        with pytest.raises(PreconditionFailedError):
            verify_grant(plan, grant, secret=secret, nonce_store=store, clock=clock)
        verify_grant(plan, grant, secret=secret, nonce_store=store, precondition="rev-1", clock=clock)

    @pytest.mark.parametrize(
        "change",
        [
            {"approver": "someone-else"},
            {"nonce": "0" * 32},
            {"issued_at": 1},
            {"expires_at": 2_000_100},
            {"mac": "0" * 64},
            {"plan_id": "f" * 32},
            {"plan_digest": "0" * 64},
        ],
    )
    def test_every_grant_field_is_bound(
        self, plan: Plan, secret: str, clock: Clock, change: dict[str, Any]
    ) -> None:
        grant = dataclasses.replace(_approve(plan, secret, clock), **change)
        with pytest.raises(GrantInvalidError):
            verify_grant(plan, grant, secret=secret, nonce_store=InMemoryNonceStore(), clock=clock)

    def test_grant_does_not_transfer_to_another_plan(self, plan: Plan, secret: str, clock: Clock) -> None:
        grant = _approve(plan, secret, clock)
        body = plan.body()
        body["diff"] = ["- something else"]
        lookalike = Plan.from_dict({**body, "digest": sha256_hex(canonical_json(body))})
        assert lookalike.id == plan.id
        with pytest.raises(GrantInvalidError):
            verify_grant(lookalike, grant, secret=secret, nonce_store=InMemoryNonceStore(), clock=clock)

    def test_wrong_secret(self, plan: Plan, secret: str, clock: Clock) -> None:
        grant = _approve(plan, secret, clock)
        with pytest.raises(GrantInvalidError):
            verify_grant(
                plan, grant, secret=secrets.token_urlsafe(32), nonce_store=InMemoryNonceStore(), clock=clock
            )
        with pytest.raises(ApprovalSecretError):
            verify_grant(plan, grant, secret="tooshort", nonce_store=InMemoryNonceStore(), clock=clock)

    def test_expired_grant(self, plan: Plan, secret: str, clock: Clock) -> None:
        grant = _approve(plan, secret, clock, ttl=timedelta(minutes=1))
        clock.now = grant.expires_at
        with pytest.raises(GrantExpiredError):
            verify_grant(plan, grant, secret=secret, nonce_store=InMemoryNonceStore(), clock=clock)

    def test_future_grant_is_invalid(self, plan: Plan, secret: str, clock: Clock) -> None:
        grant = _approve(plan, secret, clock)
        clock.now -= 3600
        with pytest.raises(GrantInvalidError):
            verify_grant(plan, grant, secret=secret, nonce_store=InMemoryNonceStore(), clock=clock)

    def test_expired_plan_with_longer_grant(self, plan: Plan, secret: str, clock: Clock) -> None:
        key = secret.encode()
        now = int(clock.now)
        expires = plan.expires_at + 600
        nonce = secrets.token_hex(16)
        mac = approval_mod._mac(key, plan, approver="op", nonce=nonce, issued_at=now, expires_at=expires)
        grant = ApprovalGrant(plan.id, plan.digest, "op", nonce, now, expires, mac)
        clock.now = plan.expires_at + 1
        with pytest.raises(PlanExpiredError):
            verify_grant(plan, grant, secret=secret, nonce_store=InMemoryNonceStore(), clock=clock)

    def test_precondition_mismatch_keeps_nonce(self, plan: Plan, secret: str, clock: Clock) -> None:
        grant = _approve(plan, secret, clock)
        store = InMemoryNonceStore(clock=clock)
        with pytest.raises(PreconditionFailedError):
            verify_grant(plan, grant, secret=secret, nonce_store=store, precondition="rev-2", clock=clock)
        verify_grant(plan, grant, secret=secret, nonce_store=store, precondition="rev-1", clock=clock)

    def test_uses_constant_time_comparison(
        self, plan: Plan, secret: str, clock: Clock, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        grant = _approve(plan, secret, clock)
        seen: list[tuple[Any, Any]] = []
        real = approval_mod.hmac.compare_digest

        def spy(a: Any, b: Any) -> bool:
            seen.append((a, b))
            return real(a, b)

        monkeypatch.setattr(approval_mod.hmac, "compare_digest", spy)
        verify_grant(
            plan, grant, secret=secret, nonce_store=InMemoryNonceStore(), precondition="rev-1", clock=clock
        )
        assert any(grant.mac in pair for pair in seen)
        assert any(grant.plan_digest in pair for pair in seen)

    def test_tampered_plan_is_rejected_first(self, plan: Plan, secret: str, clock: Clock) -> None:
        grant = _approve(plan, secret, clock)
        with pytest.raises(PlanTamperedError):
            verify_grant(
                dataclasses.replace(plan, precondition="rev-9"),
                grant,
                secret=secret,
                nonce_store=InMemoryNonceStore(),
                clock=clock,
            )


class TestGrantSerialization:
    def test_round_trip(self, plan: Plan, secret: str, clock: Clock) -> None:
        grant = _approve(plan, secret, clock)
        assert ApprovalGrant.from_dict(grant.to_dict()) == grant

    @pytest.mark.parametrize(
        "change",
        [{"extra": 1}, {"issued_at": "soon"}, {"nonce": "xyz"}, {"mac": "short"}],
    )
    def test_malformed(self, plan: Plan, secret: str, clock: Clock, change: dict[str, Any]) -> None:
        data = _approve(plan, secret, clock).to_dict() | change
        with pytest.raises(GrantInvalidError):
            ApprovalGrant.from_dict(data)


class TestNonceStores:
    def test_memory_store_prunes_expired(self) -> None:
        clock = Clock(100.0)
        store = InMemoryNonceStore(clock=clock)
        nonce = secrets.token_hex(16)
        assert store.burn(nonce, expires_at=150)
        assert not store.burn(nonce, expires_at=150)
        clock.now = 200.0
        assert store.burn(nonce, expires_at=250)

    def test_file_store(self, tmp_path: Path) -> None:
        directory = tmp_path / "nonces"
        store = FileNonceStore(directory)
        nonce = secrets.token_hex(16)
        assert store.burn(nonce, expires_at=150)
        assert not store.burn(nonce, expires_at=150)
        assert stat.S_IMODE(directory.stat().st_mode) == 0o700
        assert stat.S_IMODE((directory / nonce).stat().st_mode) == 0o600
        with pytest.raises(GrantInvalidError):
            store.burn("../escape", expires_at=1)

    def test_file_store_prune(self, tmp_path: Path) -> None:
        store = FileNonceStore(tmp_path)
        old, fresh = secrets.token_hex(16), secrets.token_hex(16)
        store.burn(old, expires_at=100)
        store.burn(fresh, expires_at=1000)
        garbage = secrets.token_hex(16)
        (tmp_path / garbage).write_text("not-a-number")
        (tmp_path / "README").write_text("ignored")
        assert store.prune(now=500) == 1
        assert not (tmp_path / old).exists()
        assert (tmp_path / fresh).exists()
        assert (tmp_path / garbage).exists()
        assert store.prune() == 1
