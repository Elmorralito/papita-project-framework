from __future__ import annotations

import json
import logging
import secrets
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from papita.core import context
from papita.core.errors import ErrorRegistry, NotFoundError, RateLimitedError, error_body
from papita.core.idempotency import (
    IdempotencyKeyRequiredError,
    IdempotencyScope,
    StoredResponse,
    request_hash,
    run_idempotent,
)
from papita.core.logging import JsonFormatter, RedactingFilter, redact
from papita.core.pagination import InvalidCursorError, PageRequest, decode_cursor, encode_cursor
from papita.core.search import InvalidSearchQueryError, escape_like, parse_search
from papita.core.settings import (
    Environment,
    PlatformSettings,
    forbid_wildcard_origins,
    https_redirect_uri,
    reject_placeholder,
    require_secret,
)

IDEM_KEY = "-".join(["idem", "test", "0001"])


class TestErrors:
    def test_envelope_shape(self) -> None:
        body = error_body("X", "msg", details={"a": 1}, correlation_id="cid")
        assert body == {
            "error": {"error_code": "X", "message": "msg", "details": {"a": 1}, "correlation_id": "cid"}
        }

    def test_unexposed_message_uses_default(self) -> None:
        err = NotFoundError("internal detail", expose=False)
        assert err.public_message == NotFoundError.default_message

    def test_rate_limited_sets_retry_after(self) -> None:
        err = RateLimitedError(0)
        assert err.headers["Retry-After"] == "1"
        assert err.http_status == 429

    def test_registry_resolves_by_mro(self) -> None:
        class Base(Exception): ...

        class Child(Base): ...

        reg = ErrorRegistry()
        reg.register(Base, http_status=409, code="BASE")
        assert reg.resolve(Child()).code == "BASE"  # type: ignore[union-attr]
        assert reg.resolve(ValueError()) is None
        assert reg.registered_types() == (Base,)

    def test_registry_rejects_success_status(self) -> None:
        with pytest.raises(ValueError, match="4xx or 5xx"):
            ErrorRegistry().register(Exception, http_status=200, code="OK")


class TestContext:
    def test_bind_and_reset(self) -> None:
        with context.bind(correlation_id="abcdefgh", tenant_id="t1"):
            assert context.snapshot()["tenant_id"] == "t1"
        assert context.snapshot()["tenant_id"] is None

    def test_unknown_key(self) -> None:
        with pytest.raises(KeyError), context.bind(nope="x"):
            pass

    @pytest.mark.parametrize("bad", [None, "", "short", "x" * 200, "has space here", "<script>"])
    def test_correlation_id_rejects_bad_input(self, bad: str | None) -> None:
        assert context.ensure_correlation_id(bad) != bad

    def test_correlation_id_accepts_good_input(self) -> None:
        assert context.ensure_correlation_id("req-12345678") == "req-12345678"


class TestRedaction:
    @pytest.mark.parametrize(
        ("raw", "leak"),
        [
            ("Authorization: Bearer abc.def.ghijklmnop", "abc.def.ghijklmnop"),
            ("dsn=postgresql://app:hunter2pass@db:5432/x", "hunter2pass"),
            ('{"password": "s3cr3t-value"}', "s3cr3t-value"),
            ("api_key=AKSDJHFKSJDHFKJSDHF", "AKSDJHFKSJDHFKJSDHF"),
            ("token eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.c2lnbmF0dXJlX2hlcmU", "eyJhbGciOiJIUzI1NiJ9"),
            ("using pat_" + "A" * 40, "A" * 40),
        ],
    )
    def test_redacts(self, raw: str, leak: str) -> None:
        assert leak not in redact(raw)

    def test_filter_folds_args(self) -> None:
        record = logging.makeLogRecord({"msg": "connect %s", "args": ("postgresql://u:pw123456@h/db",)})
        RedactingFilter().filter(record)
        assert "pw123456" not in record.getMessage()

    def test_json_formatter(self) -> None:
        record = logging.makeLogRecord({"msg": "hello", "levelname": "INFO", "name": "t", "tenant_id": "t1"})
        payload = json.loads(JsonFormatter(service="svc", environment="ci").format(record))
        assert payload["message"] == "hello"
        assert payload["service"] == "svc"
        assert payload["tenant_id"] == "t1"


class TestSettingsGuards:
    def test_require_secret(self) -> None:
        good = secrets.token_urlsafe(32)
        assert require_secret(good, name="k").get_secret_value() == good
        for bad in (None, "short", "a" * 40, "change-me-" + "x" * 40, "<" + "y" * 40 + ">"):
            with pytest.raises(ValueError):
                require_secret(bad, name="k")

    def test_reject_placeholder(self) -> None:
        with pytest.raises(ValueError):
            reject_placeholder("example-secret-value", name="k")
        assert reject_placeholder("Qm9vbGVhbi1yZWFsLXZhbHVl", name="k")

    def test_redirect_uri(self) -> None:
        assert https_redirect_uri("https://app.example.com/cb")
        assert https_redirect_uri("http://localhost:3000/cb")
        for bad in (
            "http://app.example.com/cb",
            "https://u:p@x.example.com/cb",
            "https://x.example.com/cb?a=1",
        ):
            with pytest.raises(ValueError):
                https_redirect_uri(bad)

    def test_wildcard_origins(self) -> None:
        with pytest.raises(ValueError):
            forbid_wildcard_origins(["https://*.example.com"])
        with pytest.raises(ValueError):
            forbid_wildcard_origins(["https://example.com/path"])

    def test_hardened_requires_hosts(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("PAPITA_ENVIRONMENT", "prod")
        with pytest.raises(ValidationError):
            PlatformSettings()
        monkeypatch.setenv("PAPITA_ALLOWED_HOSTS", '["app.example.com"]')
        settings = PlatformSettings()
        assert settings.environment is Environment.PROD
        assert settings.public_summary()["environment"] == "prod"

    def test_docs_disabled_in_prod(self) -> None:
        with pytest.raises(ValidationError):
            PlatformSettings(environment="prod", allowed_hosts=["a.example.com"], docs_enabled=True)

    def test_service_name(self) -> None:
        with pytest.raises(ValidationError):
            PlatformSettings(service_name="Bad_Name")


class TestPagination:
    def test_roundtrip_signed(self) -> None:
        key = b"k" * 32
        cur = encode_cursor({"id": "1", "ts": "2024"}, key=key)
        assert decode_cursor(cur, key=key) == {"id": "1", "ts": "2024"}

    def test_tamper_detected(self) -> None:
        key = b"k" * 32
        cur = encode_cursor({"id": "1"}, key=key)
        forged = encode_cursor({"id": "2"}) + "." + cur.split(".")[1]
        with pytest.raises(InvalidCursorError):
            decode_cursor(forged, key=key)
        with pytest.raises(InvalidCursorError):
            decode_cursor(encode_cursor({"id": "1"}), key=key)

    @pytest.mark.parametrize("bad", ["", "!!!", "x" * 5000, encode_cursor({"a": 1}) + ".sig"])
    def test_garbage(self, bad: str) -> None:
        with pytest.raises(InvalidCursorError):
            decode_cursor(bad)

    def test_page_request_clamps(self) -> None:
        assert PageRequest(limit=10_000).limit == 200
        assert PageRequest(limit=0).limit == 1


class TestSearch:
    def test_parse(self) -> None:
        q = parse_search('author:me created:>=2024-01-01 deleted:false "two words" plain')
        assert q.author_is_me and q.deleted is False
        assert q.created is not None and q.created.gte == datetime(2024, 1, 1, tzinfo=UTC)
        assert q.text == "two words plain"

    def test_le_is_end_of_day(self) -> None:
        q = parse_search("created:<=2024-01-31")
        assert q.created is not None and q.created.lt == datetime(2024, 2, 1, tzinfo=UTC)

    @pytest.mark.parametrize("bad", ["created:tomorrow", "deleted:maybe", '"unterminated', "x" * 300])
    def test_invalid(self, bad: str) -> None:
        with pytest.raises(InvalidSearchQueryError):
            parse_search(bad)

    def test_escape_like(self) -> None:
        assert escape_like("50%_off\\") == "50\\%\\_off\\\\"


class TestIdempotencyContract:
    def test_scope_validation(self) -> None:
        with pytest.raises(IdempotencyKeyRequiredError):
            IdempotencyScope("t", "p", "post", "/x", "bad key")
        scope = IdempotencyScope("t", "p", "post", "/items/{id}", IDEM_KEY)
        assert scope.method == "POST"

    def test_hash_covers_path_params(self) -> None:
        assert request_hash({"a": 1}, {"id": "1"}) != request_hash({"a": 1}, {"id": "2"})
        assert request_hash({"a": 1, "b": 2}) == request_hash({"b": 2, "a": 1})

    def test_run_idempotent_replays(self) -> None:
        class MemoryStore:
            def __init__(self) -> None:
                self.saved: dict[str, StoredResponse] = {}

            def begin(self, scope: IdempotencyScope, req_hash: str) -> StoredResponse | None:
                return self.saved.get(scope.lock_name())

            def complete(self, scope: IdempotencyScope, req_hash: str, response: StoredResponse) -> None:
                self.saved[scope.lock_name()] = response

        store = MemoryStore()
        scope = IdempotencyScope("t", "p", "POST", "/x", IDEM_KEY)
        calls = []

        def execute() -> StoredResponse:
            calls.append(1)
            return StoredResponse(201, {"ok": True})

        first, replayed1 = run_idempotent(store, scope, "h", execute)
        second, replayed2 = run_idempotent(store, scope, "h", execute)
        assert (replayed1, replayed2) == (False, True)
        assert first == second and len(calls) == 1
