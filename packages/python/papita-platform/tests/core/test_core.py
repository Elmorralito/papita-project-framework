from __future__ import annotations

import json
import logging
import re
import secrets
import time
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
from papita.core.logging import (
    PROVIDER_TOKEN_RULES,
    REDACTED,
    JsonFormatter,
    RedactingFilter,
    configure_logging,
    redact,
)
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


def _connect_with_secret_in_error() -> None:
    raise RuntimeError("db password=hunter2 refused")


def _lookup_customer() -> None:
    raise RuntimeError("lookup cust-123456 failed")


class _Leaky:
    def __str__(self) -> str:
        return "password=s3cr3t-value"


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

    @pytest.mark.parametrize(
        ("raw", "leak"),
        [
            ('password="correct horse battery"', "horse battery"),
            ("secret='two words'", "words"),
            ('{"token": "a b c"}', "b c"),
        ],
    )
    def test_quoted_values_redacted_whole(self, raw: str, leak: str) -> None:
        assert leak not in redact(raw)

    def test_dsn_password_containing_at_sign(self) -> None:
        dsn = "postgresql://app:" + "p@ss" + "@db:5432/x"
        assert redact(dsn) == "postgresql://app:[REDACTED]@db:5432/x"
        url = "https://u:pw" + "@api.example.com/x?email=" + "bob" + "@example.com"
        assert redact(url) == "https://u:[REDACTED]@api.example.com/x?email=bob@example.com"

    def test_dsn_long_password_and_long_host_are_redacted(self) -> None:
        long_password = "A" * 300
        assert redact(f"postgresql://u:{long_password}@db/x") == "postgresql://u:[REDACTED]@db/x"
        assert redact(f"postgresql://u:{'B' * 4000}@db/x") == "postgresql://u:[REDACTED]@db/x"
        host = "h" * 300 + ".example.internal"
        assert redact(f"postgresql://u:pw123@{host}/x") == f"postgresql://u:[REDACTED]@{host}/x"
        assert redact(f"postgresql://u:p@ss123@{host}/x") == f"postgresql://u:[REDACTED]@{host}/x"

    def test_dsn_without_username_is_redacted(self) -> None:
        assert redact("redis://:hunter2pass@cache.example.internal:6379/0") == (
            "redis://:[REDACTED]@cache.example.internal:6379/0"
        )

    def test_dsn_rule_does_not_span_json_fields(self) -> None:
        raw = json.dumps({"dsn": "postgresql://u:pw123@db/x", "contact": "ops" + "@" + "example.com"})
        assert json.loads(redact(raw)) == {
            "dsn": "postgresql://u:[REDACTED]@db/x",
            "contact": "ops" + "@" + "example.com",
        }
        repr_like = "{'url': 'https://app.example.com:8443/x', 'by': 'ops" + "@" + "example.com'}"
        assert redact(repr_like) == repr_like

    def test_provider_token_rules_cover_payment_cloud_and_repo_tokens(self) -> None:
        body = secrets.token_hex(12)
        tokens = (
            "_".join(["sk", "live", body]),
            "_".join(["rk", "live", body]),
            "_".join(["sk", "test", body]),
            "".join(["AI", "za", secrets.token_hex(18)[:35]]),
            "-".join(["glpat", secrets.token_hex(10)]),
        )
        for token in tokens:
            assert redact(f"key {token} end", PROVIDER_TOKEN_RULES) == f"key {REDACTED} end"
        short = "_".join(["sk", "live", secrets.token_hex(8)])
        assert redact(f"key {short} end", PROVIDER_TOKEN_RULES) == f"key {short} end"

    def test_dsn_very_long_password_is_redacted(self) -> None:
        password = secrets.token_urlsafe(3750)[:5000]
        assert redact(f"postgresql://u:{password}@db.example.internal/x") == (
            "postgresql://u:[REDACTED]@db.example.internal/x"
        )
        assert redact(f"redis://:{password}@cache/0 and more") == "redis://:[REDACTED]@cache/0 and more"

    def test_dsn_nested_in_another_url_is_redacted(self) -> None:
        raw = (
            "https://proxy.example.com/?target=postgresql://u:"
            + "pw123"
            + "@db/x,redis://:"
            + "pw456"
            + "@c/0"
        )
        out = redact(raw)
        assert "pw123" not in out and "pw456" not in out
        assert out.startswith("https://proxy.example.com/?target=postgresql://u:[REDACTED]@db/x")

    @pytest.mark.parametrize("unit", ["://a:", "://a:@", "://a:b@", "://a/", "a:b@", "://"])
    def test_dsn_rule_is_linear_on_hostile_input(self, unit: str) -> None:
        hostile = unit * (1_000_000 // len(unit))
        started = time.perf_counter()
        redact(hostile)
        assert time.perf_counter() - started < 1.5
        tail = "x://" + "a:" * 500_000 + "@h"
        started = time.perf_counter()
        assert redact(tail) == "x://a:[REDACTED]@h"
        assert time.perf_counter() - started < 1.5

    def test_extras_redacted(self) -> None:
        record = logging.makeLogRecord(
            {"msg": "connect", "levelname": "INFO", "name": "t", "dsn": "postgresql://u:pw123456@h/db"}
        )
        RedactingFilter().filter(record)
        payload = json.loads(JsonFormatter(service="svc", environment="ci").format(record))
        assert "pw123456" not in json.dumps(payload)
        unfiltered = logging.makeLogRecord({"msg": "m", "name": "t", "auth": "Bearer abcdefghijklmnop"})
        assert "abcdefghijklmnop" not in JsonFormatter(service="svc", environment="ci").format(unfiltered)

    def test_nested_extras_redacted(self) -> None:
        headers = {"Authorization": "Bearer abcdefghijklmnop", "x-api-key": 12345678, "accept": "text/html"}
        extras = {
            "request": {"headers": headers, "dsn": ["redis://:hunter2pass@cache/0"], "prompt_tokens": 42},
            "client_secret": "plain-value",
        }
        record = logging.makeLogRecord({"msg": "m", "name": "t", **extras})
        RedactingFilter().filter(record)
        assert record.request == {
            "headers": {"Authorization": "[REDACTED]", "x-api-key": "[REDACTED]", "accept": "text/html"},
            "dsn": ["redis://:[REDACTED]@cache/0"],
            "prompt_tokens": 42,
        }
        assert record.client_secret == "[REDACTED]"
        assert headers["Authorization"] == "Bearer abcdefghijklmnop"
        unfiltered = logging.makeLogRecord({"msg": "m", "name": "t", **extras, "obj": _Leaky()})
        out = JsonFormatter(service="svc", environment="ci").format(unfiltered)
        assert "abcdefghijklmnop" not in out and "hunter2pass" not in out and "plain-value" not in out
        assert "12345678" not in out and "s3cr3t-value" not in out
        assert json.loads(out)["request"]["prompt_tokens"] == 42

    def test_session_header_extras_redacted(self) -> None:
        session = "sid=" + secrets.token_hex(16)
        headers = {
            "Cookie": session,
            "set-cookie": [session + "; HttpOnly"],
            "Proxy-Authorization": "Negotiate " + secrets.token_hex(16),
            "cookies_enabled": True,
            "accept": "text/html",
        }
        record = logging.makeLogRecord({"msg": "m", "name": "t", "request": {"headers": headers}})
        RedactingFilter().filter(record)
        assert record.request["headers"] == {
            "Cookie": "[REDACTED]",
            "set-cookie": "[REDACTED]",
            "Proxy-Authorization": "[REDACTED]",
            "cookies_enabled": True,
            "accept": "text/html",
        }

    def test_custom_rules_reach_json_message_exc_and_objects(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        class _Customer:
            def __str__(self) -> str:
                return "customer cust-123456"

        root = logging.getLogger()
        saved = (root.handlers[:], root.level)
        rule = (re.compile(r"\bcust-\d{6}\b"), "[CUSTOMER]")
        try:
            configure_logging(service="svc", environment="ci", extra_rules=iter([rule]))
            try:
                _lookup_customer()
            except RuntimeError:
                logging.getLogger("t").exception("for cust-123456", extra={"who": _Customer()})
        finally:
            root.handlers[:], root.level = saved[0], saved[1]
        out = capsys.readouterr().out
        payload = json.loads(out)
        assert "cust-123456" not in out
        assert payload["message"] == "for [CUSTOMER]"
        assert payload["who"] == "customer [CUSTOMER]"
        assert "lookup [CUSTOMER] failed" in payload["exc"]

    def test_nested_extras_are_bounded(self) -> None:
        deep: dict[str, object] = {"leaf": "Bearer abcdefghijklmnop"}
        for _ in range(20):
            deep = {"child": deep}
        record = logging.makeLogRecord({"msg": "m", "name": "t", "deep": deep, "many": list(range(1000))})
        RedactingFilter().filter(record)
        node = record.deep
        for _ in range(8):
            node = node["child"]
        assert node == "[TRUNCATED]"
        assert record.many[:3] == [0, 1, 2] and len(record.many) == 257 and record.many[-1] == "[TRUNCATED]"

    def test_plain_formatter_redacts_traceback(self, capsys: pytest.CaptureFixture[str]) -> None:
        root = logging.getLogger()
        saved = (root.handlers[:], root.level)
        try:
            configure_logging(service="svc", environment="ci", json_output=False)
            try:
                _connect_with_secret_in_error()
            except RuntimeError:
                logging.getLogger("t").exception("failed")
        finally:
            root.handlers[:], root.level = saved[0], saved[1]
        out = capsys.readouterr().out
        assert "RuntimeError" in out
        assert "hunter2" not in out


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

    @pytest.mark.parametrize(
        "bad",
        [
            "https://example.com/",
            "https://example.com?x=1",
            "https://example.com#frag",
            "https://user:pw@example.com",
            "https://user@example.com",
            "ftp://example.com",
            "https://App.Example.com",
            "HTTPS://app.example.com",
            "https://app.example.com:443",
            "http://app.example.com:80",
            "https://app.example.com:70000",
            "https://app.example.com:0",
            "https://app.example.com:abc",
            "https://app.example.com:",
        ],
    )
    def test_origins_must_be_scheme_and_host_only(self, bad: str) -> None:
        with pytest.raises(ValueError, match="not an origin"):
            forbid_wildcard_origins([bad])

    def test_origins_accept_host_and_port(self) -> None:
        origins = [
            "https://app.example.com",
            "http://localhost:3000",
            "https://app.example.com:80",
            "http://[::1]:8080",
        ]
        assert forbid_wildcard_origins(origins) == origins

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

    def test_repeated_created_filters_intersect(self) -> None:
        q = parse_search("created:>=2024-01-01 created:<2024-02-01")
        assert q.created is not None
        assert (q.created.gte, q.created.lt) == (
            datetime(2024, 1, 1, tzinfo=UTC),
            datetime(2024, 2, 1, tzinfo=UTC),
        )
        narrowed = parse_search(
            "created:>=2024-01-10 created:>=2024-01-01 created:<2024-03-01 created:<2024-02-01"
        )
        assert narrowed.created is not None
        assert (narrowed.created.gte, narrowed.created.lt) == (
            datetime(2024, 1, 10, tzinfo=UTC),
            datetime(2024, 2, 1, tzinfo=UTC),
        )

    @pytest.mark.parametrize(
        "query",
        [
            "created:>=2024-02-01 created:<2024-01-01",
            "created:>=2024-02-01 created:<2024-02-01",
            "created:2024-01-01 created:2024-01-02",
            "created:>2024-01-31 created:<=2024-01-31",
        ],
    )
    def test_contradictory_created_filters_are_rejected(self, query: str) -> None:
        with pytest.raises(InvalidSearchQueryError) as info:
            parse_search(query)
        assert info.value.details == {"field": "created"}

    def test_escape_like(self) -> None:
        assert escape_like("50%_off\\") == "50\\%\\_off\\\\"


class TestIdempotencyContract:
    def test_scope_validation(self) -> None:
        with pytest.raises(IdempotencyKeyRequiredError):
            IdempotencyScope("t", "p", "post", "/x", "bad key")
        scope = IdempotencyScope("t", "p", "post", "/items/{id}", IDEM_KEY)
        assert scope.method == "POST"

    @pytest.mark.parametrize(
        ("tenant", "principal", "method"),
        [("t" * 65, "p", "POST"), ("t", "p" * 129, "POST"), ("t", "p", "PROPPATCHX")],
    )
    def test_scope_fits_storage_columns(self, tenant: str, principal: str, method: str) -> None:
        with pytest.raises(ValueError, match="at most"):
            IdempotencyScope(tenant, principal, method, "/x", IDEM_KEY)
        IdempotencyScope("t" * 64, "p" * 128, "DELETE", "/x", IDEM_KEY)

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
