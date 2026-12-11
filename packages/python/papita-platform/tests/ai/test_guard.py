"""SSRF guard tests. Only documentation ranges and example.com names are used.

The stdlib treats 192.0.2.0/24 as private (documentation range), so tests that need a
"passing" address opt in with ``allow_private=True``; the globally-routable path is
exercised with an address subclass rather than a real public IP.
"""

from __future__ import annotations

import ipaddress
import socket
from typing import Any

import pytest

from papita.ai import UnsafeURLError, blocked_reason, build_policy, ssrf, validate_outbound_url
from papita.ai.guard import host_allowed, normalize_host


class GlobalTestAddress(ipaddress.IPv4Address):
    """Behaves like a globally routable address without naming a real one."""

    is_private = False  # type: ignore[assignment]
    is_global = True  # type: ignore[assignment]


class NonGlobalTestAddress(ipaddress.IPv4Address):
    is_private = False  # type: ignore[assignment]
    is_global = False  # type: ignore[assignment]


def ok(url: str, resolver: Any, **kwargs: Any) -> Any:
    return validate_outbound_url(url, resolver=resolver, allow_private=True, **kwargs)


class TestUrlRules:
    def test_valid_https(self, resolver: Any) -> None:
        target = ok("https://API.Example.com./v1/chat?x=1#frag", resolver)
        assert target.url == "https://api.example.com/v1/chat?x=1"
        assert target.host == "api.example.com"
        assert target.port == 443
        assert target.uses_default_port
        assert target.host_header == "api.example.com"
        assert [str(a) for a in target.addresses] == ["192.0.2.10"]
        assert not target.ip_literal
        assert resolver.calls == [("api.example.com", 443)]

    def test_https_required(self, resolver: Any) -> None:
        with pytest.raises(UnsafeURLError, match="https is required"):
            ok("http://api.example.com/", resolver)
        assert ok("http://api.example.com/", resolver, allow_http=True).port == 80

    @pytest.mark.parametrize(
        ("url", "match"),
        [
            ("ftp://api.example.com/", "only http"),
            ("https://user@api.example.com/", "credentials"),
            ("https://user:pw@api.example.com/", "credentials"),
            ("https://api.example.com@192.0.2.1/", "credentials"),
            ("https:///path", "no host"),
            ("https://api.example.com:99999/", "port is invalid"),
            ("https://api.example.com:8443/", "port 8443 is not allowed"),
            ("https://api.example.com/a b", "whitespace"),
            ("https://api.example.com\\@evil/", "backslash"),
            ("https://" + "a" * 2050 + ".example.com/", "too long"),
            ("https://2130706433/", "non-canonical numeric"),
            ("https://0x7f000001/", "non-canonical numeric"),
            ("https://bad_label.example.com/", "valid hostname"),
            ("https://metadata.google.internal/", "metadata hostname"),
            ("https://localhost/", "loopback hostname"),
            ("https://svc.localhost/", "loopback hostname"),
        ],
    )
    def test_refused(self, resolver: Any, url: str, match: str) -> None:
        with pytest.raises(UnsafeURLError, match=match):
            ok(url, resolver)

    def test_allowed_ports(self, resolver: Any) -> None:
        target = ok("https://api.example.com:8443/", resolver, allowed_ports=[8443])
        assert target.host_header == "api.example.com:8443"
        assert not target.uses_default_port

    def test_allowlist_exact_and_wildcard(self, make_resolver: Any) -> None:
        resolve = make_resolver(
            {h: ["192.0.2.30"] for h in ("api.example.com", "example.com", "x.example.org")}
        )
        assert ok("https://api.example.com/", resolve, allowed_hosts=["api.example.com"])
        assert ok("https://api.example.com/", resolve, allowed_hosts=["*.example.com"])
        with pytest.raises(UnsafeURLError, match="allowlist"):
            ok("https://example.com/", resolve, allowed_hosts=["*.example.com"])
        with pytest.raises(UnsafeURLError, match="allowlist"):
            ok("https://x.example.org/", resolve, allowed_hosts=["api.example.com"])
        with pytest.raises(UnsafeURLError, match="allowlist"):
            ok("https://api.example.com/", resolve, allowed_hosts=[])

    def test_allowlist_checked_before_dns(self, resolver: Any) -> None:
        with pytest.raises(UnsafeURLError, match="allowlist"):
            ok("https://llm.example.internal/", resolver, allowed_hosts=["api.example.com"])
        assert resolver.calls == []

    def test_idna_host(self, make_resolver: Any) -> None:
        resolve = make_resolver({"xn--bcher-kva.example.com": ["192.0.2.40"]})
        assert ok("https://bücher.example.com/", resolve).host == "xn--bcher-kva.example.com"


class TestResolution:
    def test_documentation_range_is_private_by_default(self, resolver: Any) -> None:
        with pytest.raises(UnsafeURLError, match="private"):
            validate_outbound_url("https://api.example.com/", resolver=resolver)

    def test_every_address_is_checked(self, make_resolver: Any) -> None:
        resolve = make_resolver({"api.example.com": ["192.0.2.10", "127.0.0.1"]})
        with pytest.raises(UnsafeURLError, match="loopback"):
            ok("https://api.example.com/", resolve)

    def test_metadata_blocked_even_when_private_allowed(self, make_resolver: Any) -> None:
        for address in (
            "169.254.169.254",
            "fd00:ec2::254",  # papita: allow-secret (SSRF vector)
            "::ffff:169.254.169.254",
        ):
            resolve = make_resolver({"api.example.com": [address]})
            with pytest.raises(UnsafeURLError, match=r"metadata|link-local"):
                ok("https://api.example.com/", resolve, allow_loopback=True)

    def test_scoped_address_from_resolver(self, make_resolver: Any) -> None:
        resolve = make_resolver({"api.example.com": ["fe80::1%en0"]})
        with pytest.raises(UnsafeURLError, match="scoped"):
            ok("https://api.example.com/", resolve)

    def test_resolution_failures_fail_closed(self, make_resolver: Any) -> None:
        with pytest.raises(UnsafeURLError, match="could not be resolved"):
            ok("https://unknown.example.com/", make_resolver({}))

        def nothing(host: str, port: int) -> list[Any]:
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("not-an-ip", port))]

        with pytest.raises(UnsafeURLError, match="did not resolve"):
            ok("https://api.example.com/", nothing)

    def test_duplicate_addresses_collapse(self, make_resolver: Any) -> None:
        resolve = make_resolver({"api.example.com": ["192.0.2.10", "192.0.2.10", "2001:db8::10"]})
        target = ok("https://api.example.com/", resolve)
        assert [str(a) for a in target.addresses] == ["192.0.2.10", "2001:db8::10"]

    def test_ip_literals_skip_dns(self, resolver: Any) -> None:
        target = ok("https://[2001:db8::5]:8443/x", resolver, allowed_ports=[8443])
        assert target.ip_literal
        assert target.host_header == "[2001:db8::5]:8443"
        assert resolver.calls == []
        for url in ("https://127.0.0.1/", "https://[::1]/", "https://0.0.0.0/", "https://[::]/"):
            with pytest.raises(UnsafeURLError):
                ok(url, resolver)

    def test_loopback_opt_in(self, make_resolver: Any) -> None:
        resolve = make_resolver({"localhost": ["127.0.0.1", "::1"]})
        target = validate_outbound_url(
            "http://localhost:11434",
            resolver=resolve,
            allow_http=True,
            allow_loopback=True,
            allowed_ports=[11434],
        )
        assert target.port == 11434


class TestBlockedReason:
    @pytest.mark.parametrize(
        ("address", "reason"),
        [
            ("0.0.0.0", "unspecified"),  # noqa: S104 - an address under test, not a bind
            ("::", "unspecified"),
            ("127.0.0.1", "loopback"),
            ("::1", "loopback"),
            ("169.254.10.1", "link-local"),
            ("fe80::1", "link-local"),
            ("224.0.0.1", "multicast"),
            ("ff02::1", "multicast"),
            ("240.0.0.1", "reserved"),
            ("10.0.0.1", "private"),  # papita: allow-secret (SSRF vector)
            ("172.16.0.1", "private"),  # papita: allow-secret (SSRF vector)
            ("192.168.0.1", "private"),  # papita: allow-secret (SSRF vector)
            ("100.64.0.1", "private"),  # papita: allow-secret (SSRF vector)
            ("fc00::1", "private"),  # papita: allow-secret (SSRF vector)
            ("fec0::1", "private"),
            ("169.254.169.254", "metadata endpoint"),
            ("fd00:ec2::254", "metadata endpoint"),  # papita: allow-secret (SSRF vector)
            ("::ffff:127.0.0.1", "loopback"),
            ("::ffff:10.0.0.1", "private"),  # papita: allow-secret (SSRF vector)
            ("2002:7f00:1::", "loopback (embedded in IPv6)"),
            ("64:ff9b::a9fe:a9fe", "metadata endpoint (embedded in IPv6)"),
        ],
    )
    def test_reasons(self, address: str, reason: str) -> None:
        assert blocked_reason(ipaddress.ip_address(address)) == reason

    def test_opt_ins(self) -> None:
        private = ipaddress.ip_address("10.0.0.1")  # papita: allow-secret (SSRF vector)
        cgnat = ipaddress.ip_address("100.64.0.1")  # papita: allow-secret (SSRF vector)
        assert blocked_reason(private, allow_private=True) is None
        assert blocked_reason(cgnat, allow_private=True) is None
        assert blocked_reason(ipaddress.ip_address("::1"), allow_loopback=True) is None
        assert blocked_reason(ipaddress.ip_address("::ffff:127.0.0.1"), allow_loopback=True) is None
        assert (
            blocked_reason(ipaddress.ip_address("169.254.169.254"), allow_private=True) == "metadata endpoint"
        )

    def test_global_and_non_global(self) -> None:
        assert blocked_reason(GlobalTestAddress("192.0.2.77")) is None
        assert blocked_reason(NonGlobalTestAddress("192.0.2.78")) == "non-global"


class TestHelpers:
    def test_normalize_host(self) -> None:
        assert normalize_host("[2001:DB8::1]") == "2001:db8::1"
        with pytest.raises(UnsafeURLError, match="empty"):
            normalize_host(" . ")
        with pytest.raises(UnsafeURLError, match="valid hostname"):
            normalize_host("a" * 64 + ".example.com")
        with pytest.raises(UnsafeURLError, match="valid hostname"):
            normalize_host("xn--a.example.com\udcff")

    def test_host_allowed(self) -> None:
        assert host_allowed("a.b.example.com", ["*.example.com"])
        assert not host_allowed("example.com", ["*.example.com"])

    def test_build_policy_validation(self) -> None:
        with pytest.raises(TypeError, match="collection"):
            build_policy(allowed_hosts="api.example.com")
        with pytest.raises(ValueError, match="allowed_ports"):
            build_policy(allowed_ports=[0])
        policy = build_policy(allowed_hosts=["API.example.com", "*.Example.org"])
        assert policy.allowed_hosts == frozenset({"api.example.com", "*.example.org"})

    def test_ssrf_alias(self) -> None:
        assert ssrf.validate_outbound_url is validate_outbound_url
