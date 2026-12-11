from __future__ import annotations

from typing import Any

import httpx
import pytest

from papita.ai import (
    PinnedAsyncTransport,
    PinnedTransport,
    UnsafeURLError,
    build_policy,
    pinned_async_client,
)
from papita.ai.guard import ResolvedTarget
from papita.ai.pinning import pin_request


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def recorder(status: int = 200) -> tuple[list[httpx.Request], httpx.MockTransport]:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(status, json={"ok": True})

    return seen, httpx.MockTransport(handler)


def policy_for(resolver: Any) -> Any:
    return build_policy(allowed_hosts=["api.example.com"], allow_private=True, resolver=resolver)


class TestPinRequest:
    def test_rewrites_host_but_keeps_host_header_and_sni(self, resolver: Any) -> None:
        target = policy_for(resolver).validate("https://api.example.com/v1")
        request = httpx.Request("POST", "https://api.example.com/v1/chat", content=b"{}")
        pinned = pin_request(request, target, target.addresses[0])
        assert pinned.url.host == "192.0.2.10"
        assert pinned.url.path == "/v1/chat"
        assert pinned.headers["Host"] == "api.example.com"
        assert pinned.extensions["sni_hostname"] == "api.example.com"

    def test_ip_literal_has_no_sni(self, resolver: Any) -> None:
        target = build_policy(allow_private=True).validate("https://[2001:db8::7]/")
        pinned = pin_request(httpx.Request("GET", "https://[2001:db8::7]/"), target, target.addresses[0])
        assert "sni_hostname" not in pinned.extensions
        assert pinned.url.host == "2001:db8::7"


class TestAsyncTransport:
    async def test_connects_only_to_validated_address(self, resolver: Any) -> None:
        seen, mock = recorder()
        target = policy_for(resolver).validate("https://api.example.com/v1")
        async with httpx.AsyncClient(transport=PinnedAsyncTransport(target, inner=mock)) as client:
            response = await client.get("https://api.example.com/v1/models")
        assert response.status_code == 200
        assert seen[0].url.host == "192.0.2.10"
        assert seen[0].headers["Host"] == "api.example.com"

    async def test_refuses_other_hosts_and_ports(self, resolver: Any) -> None:
        _, mock = recorder()
        target = policy_for(resolver).validate("https://api.example.com/")
        async with httpx.AsyncClient(transport=PinnedAsyncTransport(target, inner=mock)) as client:
            for url in (
                "https://other.example.com/",
                "https://api.example.com:8443/",
                "http://api.example.com/",
            ):
                with pytest.raises(UnsafeURLError, match="pinned target"):
                    await client.get(url)

    async def test_falls_back_to_next_address_on_connect_error(self, make_resolver: Any) -> None:
        resolve = make_resolver({"api.example.com": ["192.0.2.10", "192.0.2.11"]})
        seen: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request.url.host)
            if request.url.host == "192.0.2.10":
                raise httpx.ConnectError("refused", request=request)
            return httpx.Response(204)

        target = policy_for(resolve).validate("https://api.example.com/")
        transport = PinnedAsyncTransport(target, inner=httpx.MockTransport(handler))
        async with httpx.AsyncClient(transport=transport) as client:
            assert (await client.get("https://api.example.com/")).status_code == 204
        assert seen == ["192.0.2.10", "192.0.2.11"]

    async def test_last_connect_error_propagates(self, resolver: Any) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("refused", request=request)

        target = policy_for(resolver).validate("https://api.example.com/")
        transport = PinnedAsyncTransport(target, inner=httpx.MockTransport(handler))
        async with httpx.AsyncClient(transport=transport) as client:
            with pytest.raises(httpx.ConnectError):
                await client.get("https://api.example.com/")

    async def test_revalidates_after_ttl_and_blocks_rebinding(self, make_resolver: Any) -> None:
        resolve = make_resolver({"api.example.com": [["192.0.2.10"], ["192.0.2.12"], ["127.0.0.1"]]})
        policy = policy_for(resolve)
        clock = Clock()
        seen, mock = recorder()
        transport = PinnedAsyncTransport(
            policy.validate("https://api.example.com/"), inner=mock, policy=policy, ttl=60, clock=clock
        )
        async with httpx.AsyncClient(transport=transport) as client:
            await client.get("https://api.example.com/")
            clock.now += 61
            await client.get("https://api.example.com/")
            assert transport.target.addresses[0].compressed == "192.0.2.12"
            clock.now += 61
            with pytest.raises(UnsafeURLError, match="loopback"):
                await client.get("https://api.example.com/")
        assert [r.url.host for r in seen] == ["192.0.2.10", "192.0.2.12"]

    async def test_ttl_none_pins_forever(self, make_resolver: Any) -> None:
        resolve = make_resolver({"api.example.com": ["192.0.2.10"]})
        policy = policy_for(resolve)
        clock = Clock()
        _, mock = recorder()
        transport = PinnedAsyncTransport(
            policy.validate("https://api.example.com/"), inner=mock, policy=policy, ttl=None, clock=clock
        )
        clock.now += 10_000
        async with httpx.AsyncClient(transport=transport) as client:
            await client.get("https://api.example.com/")
        assert len(resolve.calls) == 1

    def test_invalid_construction(self, resolver: Any) -> None:
        target = policy_for(resolver).validate("https://api.example.com/")
        with pytest.raises(ValueError, match="ttl"):
            PinnedAsyncTransport(target, ttl=0)
        empty = ResolvedTarget(
            url="https://api.example.com", scheme="https", host="api.example.com", port=443, addresses=()
        )
        with pytest.raises(UnsafeURLError, match="no validated addresses"):
            PinnedTransport(empty)

    async def test_pinned_async_client_settings(self, resolver: Any) -> None:
        target = policy_for(resolver).validate("https://api.example.com/")
        _, mock = recorder()
        client = pinned_async_client(target, timeout=5, transport=mock, headers={"X-Trace": "1"})
        assert client.follow_redirects is False
        assert client.trust_env is False
        assert client.timeout.read == 5
        await client.aclose()


class TestSyncTransport:
    def test_sync_pinning_fallback_and_refresh(self, make_resolver: Any) -> None:
        resolve = make_resolver({"api.example.com": [["192.0.2.10", "192.0.2.11"], ["192.0.2.13"]]})
        policy = policy_for(resolve)
        clock = Clock()
        seen: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request.url.host)
            if request.url.host == "192.0.2.10":
                raise httpx.ConnectError("refused", request=request)
            return httpx.Response(200)

        transport = PinnedTransport(
            policy.validate("https://api.example.com/"),
            inner=httpx.MockTransport(handler),
            policy=policy,
            ttl=30,
            clock=clock,
        )
        with httpx.Client(transport=transport) as client:
            client.get("https://api.example.com/a")
            clock.now += 31
            client.get("https://api.example.com/b")
            with pytest.raises(UnsafeURLError):
                client.get("https://other.example.com/")
        assert seen == ["192.0.2.10", "192.0.2.11", "192.0.2.13"]
