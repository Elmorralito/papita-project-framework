from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Annotated, Any

import anyio
import pytest
from fastapi import APIRouter, Depends, HTTPException
from fastapi.testclient import TestClient
from pydantic import BaseModel
from starlette.requests import Request

from papita.core.errors import ErrorRegistry, ForbiddenError, NotFoundError
from papita.core.settings import PlatformSettings
from papita.web import (
    AccessZone,
    CsrfConfig,
    HealthRegistry,
    IdempotencyKey,
    NetworkZone,
    TrustedProxies,
    access_zone,
    create_app,
    require_zones,
)
from papita.web.dependencies import ClientIp, client_ip
from papita.web.middleware import MetricsMiddleware, TrustedHostMiddleware

# Built at runtime so secret scanners do not mistake test fixtures for credentials.
IDEM_KEY = "-".join(["idem", "test", "0001"])


class Item(BaseModel):
    name: str


class DomainBoom(Exception):
    pass


def build(**overrides: Any) -> TestClient:
    router = APIRouter()

    @router.get("/v1/items/{item_id}")
    def get_item(item_id: str) -> dict[str, str]:
        if item_id == "missing":
            raise NotFoundError()
        if item_id == "teapot":
            raise HTTPException(status_code=418, detail="short and stout")
        if item_id == "domain":
            raise DomainBoom("secret internal detail")
        if item_id == "crash":
            raise RuntimeError("db password=hunter2")
        if item_id == "hidden":
            raise NotFoundError("internal detail", details={"table": "internal_table"}, expose=False)
        return {"id": item_id}

    @router.post("/v1/items", status_code=201)
    def create_item(item: Item, key: IdempotencyKey) -> dict[str, str]:
        return {"name": item.name, "key": key}

    @router.get("/v1/whoami")
    def whoami(ip: ClientIp) -> dict[str, str | None]:
        return {"ip": ip}

    registry = ErrorRegistry()
    registry.register(DomainBoom, http_status=409, code="DOMAIN_BOOM", message="Domain conflict")
    settings = overrides.pop("settings", PlatformSettings(environment="ci", max_body_bytes=2048))
    app = create_app(settings, routers=[router], error_registry=registry, metrics="route", **overrides)
    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture
def client() -> TestClient:
    return build()


def test_ok_and_headers(client: TestClient) -> None:
    res = client.get("/api/v1/items/1", headers={"X-Correlation-ID": "client-cid-123"})
    assert res.status_code == 200
    assert res.headers["x-correlation-id"] == "client-cid-123"
    assert res.headers["x-content-type-options"] == "nosniff"
    assert res.headers["cache-control"] == "no-store"
    assert "strict-transport-security" not in res.headers


def test_bad_correlation_id_replaced(client: TestClient) -> None:
    res = client.get("/api/v1/items/1", headers={"X-Correlation-ID": "bad id <x>"})
    assert res.headers["x-correlation-id"] != "bad id <x>"


@pytest.mark.parametrize(
    ("item", "status", "code"),
    [
        ("missing", 404, "NOT_FOUND"),
        ("teapot", 418, "HTTP_ERROR"),
        ("domain", 409, "DOMAIN_BOOM"),
        ("crash", 500, "INTERNAL_ERROR"),
    ],
)
def test_error_envelope(client: TestClient, item: str, status: int, code: str) -> None:
    res = client.get(f"/api/v1/items/{item}")
    assert res.status_code == status
    body = res.json()["error"]
    assert body["error_code"] == code
    assert body["correlation_id"]
    assert "hunter2" not in res.text
    assert "secret internal detail" not in res.text


def test_unexposed_error_hides_details(client: TestClient) -> None:
    res = client.get("/api/v1/items/hidden")
    assert res.status_code == 404
    body = res.json()["error"]
    assert body["details"] == {}
    assert body["message"] == NotFoundError.default_message
    assert "internal_table" not in res.text


def test_unknown_route_envelope(client: TestClient) -> None:
    res = client.get("/api/v1/nope")
    assert res.status_code == 404
    assert res.json()["error"]["error_code"] == "NOT_FOUND"


def test_validation_envelope_does_not_echo_input(client: TestClient) -> None:
    res = client.post(
        "/api/v1/items", json={"name": 123, "password": "pw"}, headers={"Idempotency-Key": "k" * 10}
    )
    assert res.status_code == 422
    assert res.json()["error"]["error_code"] == "VALIDATION_ERROR"
    assert "input" not in res.json()["error"]["details"]["errors"][0]


def test_idempotency_key_required(client: TestClient) -> None:
    res = client.post("/api/v1/items", json={"name": "x"})
    assert res.status_code == 428
    assert res.json()["error"]["error_code"] == "IDEMPOTENCY_KEY_REQUIRED"
    ok = client.post("/api/v1/items", json={"name": "x"}, headers={"Idempotency-Key": IDEM_KEY})
    assert ok.status_code == 201


def test_body_limit(client: TestClient) -> None:
    res = client.post("/api/v1/items", content=b"x" * 5000, headers={"Idempotency-Key": IDEM_KEY})
    assert res.status_code == 413
    assert res.json()["error"]["error_code"] == "PAYLOAD_TOO_LARGE"


def test_body_limit_chunked(client: TestClient) -> None:
    def chunks() -> Iterator[bytes]:
        for _ in range(5):
            yield b"x" * 1000

    res = client.post(
        "/api/v1/items",
        content=chunks(),
        headers={"Idempotency-Key": IDEM_KEY, "content-type": "application/json"},
    )
    assert res.status_code == 413
    assert res.json()["error"]["error_code"] == "PAYLOAD_TOO_LARGE"


def test_api_prefix_matches_whole_segments(client: TestClient) -> None:
    assert "content-security-policy" in client.get("/api/v1/items/1").headers
    assert "content-security-policy" not in client.get("/apixyz").headers


def test_hung_sync_check_times_out() -> None:
    release = threading.Event()

    def hung() -> None:
        release.wait(5)

    health = HealthRegistry()
    health.add("slow", hung, timeout=0.05)
    try:
        overall, checks = anyio.run(health.run)
    finally:
        release.set()
    assert (overall, checks) == ("fail", {"slow": "timeout"})


def test_hung_sync_check_holds_one_thread_across_probes() -> None:
    release = threading.Event()
    finished = threading.Event()
    calls: list[int] = []

    def hung() -> None:
        calls.append(threading.get_ident())
        try:
            release.wait(5)
        finally:
            finished.set()

    health = HealthRegistry()
    health.add("slow", hung, timeout=0.05)
    try:
        first = anyio.run(health.run)
        second = anyio.run(health.run)
    finally:
        release.set()
    assert first == second == ("fail", {"slow": "timeout"})
    assert len(calls) == 1
    assert finished.wait(5)
    deadline = time.monotonic() + 5
    while health._running and time.monotonic() < deadline:
        time.sleep(0.01)
    assert anyio.run(health.run) == ("ok", {"slow": "ok"})
    assert len(calls) == 2


def test_health(client: TestClient) -> None:
    assert client.get("/health/live").json() == {"status": "ok"}
    assert client.get("/health/ready").status_code == 200


def test_readiness_failures() -> None:
    health = HealthRegistry()

    def boom() -> None:
        raise ConnectionError("db at 192.0.2.10 refused")

    async def fine() -> None:
        return None

    health.add("db", boom)
    health.add("cache", fine, critical=False)
    res = build(health=health).get("/health/ready")
    assert res.status_code == 503
    assert res.json() == {"status": "fail", "checks": {"db": "fail", "cache": "ok"}}
    assert "192.0.2.10" not in res.text


def test_metrics_route(client: TestClient) -> None:
    client.get("/api/v1/items/1")
    client.get("/api/v1/items/2")
    text = client.get("/metrics").text
    assert 'route="/api/v1/items/{item_id}"' in text
    assert '/items/1"' not in text


def test_metrics_skip_paths_match_whole_segments() -> None:
    observed: list[tuple[Any, ...]] = []

    async def endpoint(scope: Any, receive: Any, send: Any) -> None:
        await send({"type": "http.response.start", "status": 204, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    async def noop_send(message: Any) -> None:
        return None

    middleware = MetricsMiddleware(
        endpoint, SimpleNamespace(observe=lambda *args: observed.append(args)), skip_paths=("/health",)
    )
    for path in ("/health", "/health/ready", "/healthcare", "/api/health"):
        anyio.run(middleware, {"type": "http", "method": "GET", "path": path}, None, noop_send)
    assert [args[:3] for args in observed] == [("GET", "unmatched", 204), ("GET", "unmatched", 204)]


def test_docs_disabled_by_default(client: TestClient) -> None:
    assert client.get("/api/openapi.json").status_code == 404


def test_trusted_host_in_preprod() -> None:
    settings = PlatformSettings(environment="preprod", allowed_hosts=["app.example.com"])
    c = build(settings=settings)
    assert c.get("/api/v1/items/a", headers={"host": "evil.example.net"}).status_code == 400
    assert c.get("/healthz", headers={"host": "evil.example.net"}).status_code == 400
    res = c.get("/api/v1/items/a", headers={"host": "app.example.com"})
    assert res.status_code == 200
    assert "strict-transport-security" in res.headers


def test_trusted_host_rejection_uses_the_error_envelope() -> None:
    settings = PlatformSettings(environment="preprod", allowed_hosts=["app.example.com"])
    c = build(settings=settings)
    res = c.get("/api/v1/items/a", headers={"host": "evil.example.net"})
    assert res.status_code == 400
    assert res.headers["content-type"].startswith("application/json")
    error = res.json()["error"]
    assert error["error_code"] == "BAD_REQUEST"
    assert error["message"] == "Invalid host header"
    assert isinstance(error["correlation_id"], str) and error["correlation_id"]


def test_trusted_host_rejects_a_malformed_wildcard() -> None:
    async def app(scope: Any, receive: Any, send: Any) -> None:  # pragma: no cover - never reached
        raise AssertionError

    with pytest.raises(ValueError, match="Domain wildcard"):
        TrustedHostMiddleware(app, allowed_hosts=["api.*.example.com"])


def test_trusted_host_matches_exact_names_and_ports() -> None:
    settings = PlatformSettings(environment="preprod", allowed_hosts=["app.example.com"])
    c = build(settings=settings)
    assert c.get("/api/v1/items/a", headers={"host": "APP.example.com:8443"}).status_code == 200
    assert c.get("/api/v1/items/a", headers={"host": "evil.example.net:notaport"}).status_code == 400


def test_trusted_host_wildcard_matches_subdomains_only() -> None:
    async def ok(scope: Any, receive: Any, send: Any) -> None:
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    client = TestClient(TrustedHostMiddleware(ok, allowed_hosts=["*.example.com"]))
    assert client.get("/", headers={"host": "api.example.com"}).status_code == 200
    assert client.get("/", headers={"host": "example.com"}).status_code == 400


def test_bare_host_redirects_to_the_listed_www_form() -> None:
    settings = PlatformSettings(environment="preprod", allowed_hosts=["www.app.example.com"])
    c = build(settings=settings)
    res = c.get("/api/v1/items/a", headers={"host": "app.example.com"}, follow_redirects=False)
    assert res.status_code == 307
    assert res.headers["location"].startswith("http://www.app.example.com/")


def test_probes_pass_the_host_check_in_preprod() -> None:
    settings = PlatformSettings(environment="preprod", allowed_hosts=["app.example.com"])
    c = build(settings=settings)
    for path in ("/health/live", "/health/ready"):
        res = c.get(path, headers={"host": "192.0.2.15:8000"})
        assert res.status_code == 200, path
        assert "strict-transport-security" in res.headers


class TestCsrf:
    @pytest.fixture
    def csrf_client(self) -> TestClient:
        cfg = CsrfConfig(
            cookie_names=frozenset({"session"}), trusted_origins=frozenset({"https://app.example.com"})
        )
        return build(csrf=cfg)

    def _post(self, c: TestClient, **headers: str) -> int:
        c.cookies.set("session", "abc")
        return c.post(
            "/api/v1/items", json={"name": "x"}, headers={"Idempotency-Key": IDEM_KEY, **headers}
        ).status_code

    def test_cross_site_rejected(self, csrf_client: TestClient) -> None:
        assert self._post(csrf_client, **{"Sec-Fetch-Site": "cross-site"}) == 403

    def test_same_site_rejected_by_default(self, csrf_client: TestClient) -> None:
        assert self._post(csrf_client, **{"Sec-Fetch-Site": "same-site"}) == 403

    def test_same_origin_allowed(self, csrf_client: TestClient) -> None:
        assert self._post(csrf_client, **{"Sec-Fetch-Site": "same-origin"}) == 201

    def test_origin_checked(self, csrf_client: TestClient) -> None:
        assert self._post(csrf_client, Origin="https://evil.example.net") == 403
        assert self._post(csrf_client, Origin="https://app.example.com") == 201
        assert self._post(csrf_client, Referer="https://app.example.com/page") == 201

    def test_missing_origin_rejected(self, csrf_client: TestClient) -> None:
        assert self._post(csrf_client) == 403

    def test_exempt_paths_match_whole_segments(self) -> None:
        def cfg(*exempt: str) -> CsrfConfig:
            return CsrfConfig(cookie_names=frozenset({"session"}), exempt_paths=exempt)

        cross_site = {"Sec-Fetch-Site": "cross-site"}
        assert self._post(build(csrf=cfg("/api/v1/item")), **cross_site) == 403
        assert self._post(build(csrf=cfg("/api/v1/items")), **cross_site) == 201
        assert self._post(build(csrf=cfg("/api/v1/")), **cross_site) == 201

    def test_no_cookie_not_checked(self, csrf_client: TestClient) -> None:
        res = csrf_client.post(
            "/api/v1/items",
            json={"name": "x"},
            headers={"Idempotency-Key": IDEM_KEY, "Sec-Fetch-Site": "cross-site"},
        )
        assert res.status_code == 201


class TestClientIp:
    def test_untrusted_peer_ignores_header(self) -> None:
        proxies = TrustedProxies(["192.0.2.0/24"])
        assert proxies.client_ip("203.0.113.5", "198.51.100.1") == "203.0.113.5"

    def test_trusted_chain(self) -> None:
        proxies = TrustedProxies(["192.0.2.0/24"])
        assert proxies.client_ip("192.0.2.2", "198.51.100.66, 203.0.113.9, 192.0.2.3") == "203.0.113.9"

    def test_spoofed_leftmost_ignored(self) -> None:
        proxies = TrustedProxies(["192.0.2.0/24"])
        assert proxies.client_ip("192.0.2.2", "1.2.3.4, 203.0.113.9") == "203.0.113.9"

    def test_garbage_hop(self) -> None:
        proxies = TrustedProxies(["192.0.2.0/24"])
        assert proxies.client_ip("192.0.2.2", "not-an-ip") == "192.0.2.2"

    def test_dependency_reads_every_forwarded_header_line(self) -> None:
        app = SimpleNamespace(state=SimpleNamespace(trusted_proxies=TrustedProxies(["192.0.2.0/24"])))
        scope = {
            "type": "http",
            "headers": [(b"x-forwarded-for", b"1.2.3.4"), (b"x-forwarded-for", b"203.0.113.9")],
            "client": ("192.0.2.2", 1234),
            "app": app,
        }
        assert client_ip(Request(scope)) == "203.0.113.9"

    def test_dependency_ignores_header_without_trusted_proxies(self, client: TestClient) -> None:
        res = client.get("/api/v1/whoami", headers={"X-Forwarded-For": "198.51.100.7"})
        assert res.json()["ip"] != "198.51.100.7"


class TestAccessZone:
    @staticmethod
    def _request(
        peer: str | None,
        headers: list[tuple[bytes, bytes]],
        trusted: list[str] | None = None,
    ) -> Request:
        app = SimpleNamespace(
            state=SimpleNamespace(trusted_proxies=TrustedProxies(trusted or ["192.0.2.0/24"]))
        )
        scope = {
            "type": "http",
            "headers": headers,
            "client": (peer, 443) if peer is not None else None,
            "app": app,
        }
        return Request(scope)

    def test_trusted_proxy_accepts_known_zones(self) -> None:
        for zone in ("public", "VPN", " lan "):
            req = self._request("192.0.2.10", [(b"x-papita-zone", zone.encode())])
            assert access_zone(req) == zone.strip().lower()

    def test_untrusted_peer_fails_closed(self) -> None:
        req = self._request("203.0.113.5", [(b"x-papita-zone", b"lan")])
        with pytest.raises(ForbiddenError) as info:
            access_zone(req)
        assert info.value.code == "UNTRUSTED_NETWORK_ZONE"

    def test_missing_duplicate_or_unknown_zone_fails_closed(self) -> None:
        for headers in (
            [],
            [(b"x-papita-zone", b"vpn"), (b"x-papita-zone", b"public")],
            [(b"x-papita-zone", b"dmz")],
        ):
            req = self._request("192.0.2.10", headers)
            with pytest.raises(ForbiddenError) as info:
                access_zone(req)
            assert info.value.code == "UNTRUSTED_NETWORK_ZONE"
            assert "dmz" not in info.value.public_message

    def test_require_zones_enforces_allowed_subset_in_fastapi(self) -> None:
        router = APIRouter()

        @router.get("/v1/zone-echo")
        def zone_echo(zone: AccessZone) -> dict[str, str]:
            return {"zone": zone}

        @router.get("/v1/admin/ping")
        def admin_ping(
            zone: Annotated[NetworkZone, Depends(require_zones("vpn", "lan"))],
        ) -> dict[str, str]:
            return {"zone": zone}

        settings = PlatformSettings(environment="ci", trusted_proxies=["127.0.0.0/8", "::1/128"])
        app = create_app(settings, routers=[router], metrics="off")
        with TestClient(app, client=("127.0.0.1", 50000), raise_server_exceptions=False) as tc:
            pub_echo = tc.get("/api/v1/zone-echo", headers={"X-Papita-Zone": "public"})
            assert pub_echo.status_code == 200
            assert pub_echo.json() == {"zone": "public"}

            ok = tc.get("/api/v1/admin/ping", headers={"X-Papita-Zone": "vpn"})
            assert ok.status_code == 200
            assert ok.json() == {"zone": "vpn"}

            denied = tc.get("/api/v1/admin/ping", headers={"X-Papita-Zone": "public"})
            assert denied.status_code == 403
            assert denied.json()["error"]["error_code"] == "NETWORK_ZONE_FORBIDDEN"

            spoofed_missing = tc.get("/api/v1/admin/ping")
            assert spoofed_missing.status_code == 403
            assert spoofed_missing.json()["error"]["error_code"] == "UNTRUSTED_NETWORK_ZONE"

    def test_require_zones_validates_arguments(self) -> None:
        with pytest.raises(ValueError, match="at least one"):
            require_zones()
        with pytest.raises(ValueError, match="unknown network zone"):
            require_zones("dmz")  # type: ignore[arg-type]

