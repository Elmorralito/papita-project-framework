"""SSRF guard for outbound URLs (stdlib only).

:func:`validate_outbound_url` checks scheme, userinfo, port and host, then **resolves
DNS and checks every returned address**. A hostname that resolves to any blocked
address is refused, even if other addresses are public. The returned
:class:`ResolvedTarget` carries the validated addresses so callers can connect to
exactly those IPs (see :mod:`papita.ai.pinning`), defeating DNS rebinding between
validation and connection.

Always blocked: unspecified, link-local, multicast, reserved, scoped IPv6 and cloud
metadata addresses and hostnames (``METADATA_ADDRESSES``, ``METADATA_HOSTNAMES``).
Blocked unless opted in: loopback (``allow_loopback``) and private
ranges including RFC 1918, IPv6 ULA/site-local and carrier-grade NAT
(``allow_private``). IPv4 addresses embedded in IPv6 (IPv4-mapped, 6to4, NAT64,
Teredo) are checked as IPv4.
"""

from __future__ import annotations

import ipaddress
import re
import socket
from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from papita.ai.errors import UnsafeURLError

type IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address
type Resolver = Callable[[str, int], Iterable[tuple[Any, ...]]]
"""``socket.getaddrinfo``-compatible callable.

``(host, port) -> [(family, type, proto, canonname, sockaddr), ...]``.
"""

DEFAULT_PORTS: dict[str, int] = {"https": 443, "http": 80}
MAX_URL_LENGTH = 2048

METADATA_ADDRESSES: frozenset[IPAddress] = frozenset(
    {
        ipaddress.ip_address("169.254.169.254"),
        ipaddress.ip_address("169.254.170.2"),
        ipaddress.ip_address("100.100.100.200"),  # papita: allow-secret (blocked range)
        ipaddress.ip_address("fd00:ec2::254"),  # papita: allow-secret (blocked range)
    }
)
METADATA_HOSTNAMES: frozenset[str] = frozenset(
    {
        "metadata",
        "metadata.google.internal",
        "metadata.goog",
        "metadata.azure.internal",
        "instance-data",
        "instance-data.ec2.internal",
    }
)
CGNAT_NETWORK = ipaddress.ip_network("100.64.0.0/10")  # papita: allow-secret (blocked range)
NAT64_NETWORK = ipaddress.ip_network("64:ff9b::/96")

_LABEL = re.compile(r"^(?!-)[a-z0-9-]{1,63}(?<!-)$")


@dataclass(frozen=True, slots=True)
class ResolvedTarget:
    """A validated outbound destination.

    Attributes:
        url: Normalised URL (IDNA host, no fragment).
        scheme: ``https`` or ``http``.
        host: Normalised ASCII hostname or canonical IP literal (no brackets).
        port: Effective port.
        addresses: Every validated address the host resolved to, in resolver order.
        ip_literal: True when the URL host was an IP address.
    """

    url: str
    scheme: str
    host: str
    port: int
    addresses: tuple[IPAddress, ...]
    ip_literal: bool = False

    @property
    def uses_default_port(self) -> bool:
        """True when the port is the scheme's default."""
        return DEFAULT_PORTS[self.scheme] == self.port

    @property
    def host_header(self) -> str:
        """Value for the HTTP ``Host`` header."""
        return _authority(self.scheme, self.host, self.port)


def _authority(scheme: str, host: str, port: int) -> str:
    bracketed = f"[{host}]" if ":" in host else host
    return bracketed if DEFAULT_PORTS[scheme] == port else f"{bracketed}:{port}"


_ALWAYS_BLOCKED: tuple[tuple[str, str], ...] = (
    ("is_link_local", "link-local"),
    ("is_multicast", "multicast"),
    ("is_reserved", "reserved"),
)
"""Address properties that are refused regardless of options (checked after loopback)."""


def blocked_reason(
    address: IPAddress,
    *,
    allow_private: bool = False,
    allow_loopback: bool = False,
) -> str | None:
    """Return why ``address`` must not be contacted, or ``None`` when it is allowed."""
    if address in METADATA_ADDRESSES:
        return "metadata endpoint"
    if isinstance(address, ipaddress.IPv6Address):
        if address.scope_id:
            return "scoped address"
        if address.ipv4_mapped is not None:
            return blocked_reason(
                address.ipv4_mapped, allow_private=allow_private, allow_loopback=allow_loopback
            )
        reason = _embedded_reason(address, allow_private=allow_private, allow_loopback=allow_loopback)
        if reason is not None:
            return reason
    return _category_reason(address, allow_private=allow_private, allow_loopback=allow_loopback)


def _embedded_reason(
    address: ipaddress.IPv6Address, *, allow_private: bool, allow_loopback: bool
) -> str | None:
    for embedded in _embedded_ipv4(address):
        reason = blocked_reason(embedded, allow_private=allow_private, allow_loopback=allow_loopback)
        if reason is not None:
            return f"{reason} (embedded in IPv6)"
    return None


def _is_private(address: IPAddress) -> bool:
    if address.is_private or address in CGNAT_NETWORK:
        return True
    return isinstance(address, ipaddress.IPv6Address) and address.is_site_local


def _category_reason(address: IPAddress, *, allow_private: bool, allow_loopback: bool) -> str | None:
    if address.is_unspecified:
        return "unspecified"
    # Loopback before the always-blocked table: ``::1`` is also flagged ``is_reserved``.
    if address.is_loopback:
        return None if allow_loopback else "loopback"
    for attribute, label in _ALWAYS_BLOCKED:
        if getattr(address, attribute):
            return label
    if _is_private(address):
        return None if allow_private else "private"
    return None if address.is_global else "non-global"


def _embedded_ipv4(address: ipaddress.IPv6Address) -> list[ipaddress.IPv4Address]:
    embedded: list[ipaddress.IPv4Address] = []
    if address.sixtofour is not None:
        embedded.append(address.sixtofour)
    if address.teredo is not None:
        embedded.extend(address.teredo)
    if address in NAT64_NETWORK:
        embedded.append(ipaddress.IPv4Address(int(address) & 0xFFFFFFFF))
    return embedded


def normalize_host(host: str) -> str:
    """Lower-case, strip a trailing dot, IDNA-encode and validate a hostname or IP literal.

    Raises:
        UnsafeURLError: Invalid or ambiguous (non-canonical numeric) host.
    """
    candidate = host.strip().lower().removeprefix("[").removesuffix("]").rstrip(".")
    if not candidate:
        raise UnsafeURLError("host is empty")
    try:
        return ipaddress.ip_address(candidate).compressed
    except ValueError:
        pass
    try:
        ascii_host = candidate.encode("idna").decode("ascii")
    except UnicodeError:
        raise UnsafeURLError("host is not a valid hostname") from None
    labels = ascii_host.split(".")
    if len(ascii_host) > 253 or not all(_LABEL.fullmatch(label) for label in labels):
        raise UnsafeURLError("host is not a valid hostname")
    last = labels[-1]
    if last.isdigit() or last.startswith("0x"):
        raise UnsafeURLError("non-canonical numeric host is not allowed")
    return ascii_host


def host_allowed(host: str, patterns: Iterable[str]) -> bool:
    """Match ``host`` against exact names/IPs or ``*.suffix`` wildcards (subdomains only)."""
    for pattern in patterns:
        if pattern.startswith("*."):
            suffix = "." + normalize_host(pattern[2:])
            if host.endswith(suffix) and len(host) > len(suffix):
                return True
        elif host == normalize_host(pattern):
            return True
    return False


@dataclass(frozen=True, slots=True)
class OutboundPolicy:
    """Reusable outbound-URL policy; :meth:`validate` applies it to one URL.

    Args:
        allowed_hosts: Exact hosts or ``*.suffix`` wildcards. ``None`` allows any host
            that passes the address checks; an empty collection refuses everything.
        allow_private: Permit private ranges (RFC 1918, ULA, site-local, CGNAT).
        allow_loopback: Permit loopback addresses and ``localhost``.
        allow_http: Permit plain ``http`` (otherwise ``https`` only).
        allowed_ports: Non-default ports that may be used; the scheme's default port
            is always allowed.
        resolver: ``getaddrinfo``-compatible resolver (injectable for tests).
    """

    allowed_hosts: frozenset[str] | None = None
    allow_private: bool = False
    allow_loopback: bool = False
    allow_http: bool = False
    allowed_ports: frozenset[int] = frozenset()
    resolver: Resolver = field(default=socket.getaddrinfo, compare=False, repr=False)

    def validate(self, url: str) -> ResolvedTarget:
        """Validate ``url`` and resolve it; see :func:`validate_outbound_url`."""
        scheme, host, port, path_and_query, literal = self._check_url(url)
        if host in METADATA_HOSTNAMES:
            raise UnsafeURLError("metadata hostname is not allowed")
        if (host == "localhost" or host.endswith(".localhost")) and not self.allow_loopback:
            raise UnsafeURLError("loopback hostname is not allowed")
        if self.allowed_hosts is not None and not host_allowed(host, self.allowed_hosts):
            raise UnsafeURLError(f"host {host!r} is not in the outbound allowlist")
        addresses = (literal,) if literal is not None else self._resolve(host, port)
        for address in addresses:
            reason = blocked_reason(
                address, allow_private=self.allow_private, allow_loopback=self.allow_loopback
            )
            if reason is not None:
                raise UnsafeURLError(f"host {host!r} resolves to a blocked address ({reason})")
        return ResolvedTarget(
            url=f"{scheme}://{_authority(scheme, host, port)}{path_and_query}",
            scheme=scheme,
            host=host,
            port=port,
            addresses=addresses,
            ip_literal=literal is not None,
        )

    def _check_url(self, url: str) -> tuple[str, str, int, str, IPAddress | None]:
        if len(url) > MAX_URL_LENGTH:
            raise UnsafeURLError("URL is too long")
        if any(ord(char) <= 0x20 or ord(char) == 0x7F for char in url) or "\\" in url:
            raise UnsafeURLError("URL contains whitespace, control characters or backslashes")
        parts = urlsplit(url)
        scheme = parts.scheme.lower()
        if scheme not in DEFAULT_PORTS:
            raise UnsafeURLError("only http(s) URLs are allowed")
        if scheme == "http" and not self.allow_http:
            raise UnsafeURLError("https is required")
        if "@" in parts.netloc or parts.username is not None or parts.password is not None:
            raise UnsafeURLError("credentials in URLs are not allowed")
        if not parts.hostname:
            raise UnsafeURLError("URL has no host")
        try:
            explicit_port = parts.port
        except ValueError:
            raise UnsafeURLError("URL port is invalid") from None
        port = DEFAULT_PORTS[scheme] if explicit_port is None else explicit_port
        if port != DEFAULT_PORTS[scheme] and port not in self.allowed_ports:
            raise UnsafeURLError(f"port {port} is not allowed")
        host = normalize_host(parts.hostname)
        literal: IPAddress | None
        try:
            literal = ipaddress.ip_address(host)
        except ValueError:
            literal = None
        path_and_query = parts.path + (f"?{parts.query}" if parts.query else "")
        return scheme, host, port, path_and_query, literal

    def _resolve(self, host: str, port: int) -> tuple[IPAddress, ...]:
        try:
            infos = list(self.resolver(host, port))
        except (OSError, UnicodeError):
            raise UnsafeURLError(f"host {host!r} could not be resolved") from None
        addresses: list[IPAddress] = []
        for info in infos:
            raw = str(info[4][0])
            if "%" in raw:
                raise UnsafeURLError(f"host {host!r} resolves to a blocked address (scoped address)")
            try:
                address = ipaddress.ip_address(raw)
            except ValueError:
                continue
            if address not in addresses:
                addresses.append(address)
        if not addresses:
            raise UnsafeURLError(f"host {host!r} did not resolve to any IP address")
        return tuple(addresses)


def validate_outbound_url(
    url: str,
    *,
    allowed_hosts: Collection[str] | None = None,
    allow_private: bool = False,
    allow_loopback: bool = False,
    allow_http: bool = False,
    allowed_ports: Collection[int] = (),
    resolver: Resolver = socket.getaddrinfo,
) -> ResolvedTarget:
    """Validate an outbound URL against SSRF and return its resolved, checked addresses.

    Rules: ``https`` only unless ``allow_http``; no userinfo; only the scheme's default
    port unless listed in ``allowed_ports``; host must match ``allowed_hosts`` when
    given; DNS is resolved and **every** address must pass :func:`blocked_reason`.

    Raises:
        UnsafeURLError: The URL violates the policy or cannot be resolved (fail closed).
    """
    return build_policy(
        allowed_hosts=allowed_hosts,
        allow_private=allow_private,
        allow_loopback=allow_loopback,
        allow_http=allow_http,
        allowed_ports=allowed_ports,
        resolver=resolver,
    ).validate(url)


def build_policy(
    *,
    allowed_hosts: Collection[str] | None = None,
    allow_private: bool = False,
    allow_loopback: bool = False,
    allow_http: bool = False,
    allowed_ports: Collection[int] = (),
    resolver: Resolver = socket.getaddrinfo,
) -> OutboundPolicy:
    """Build an :class:`OutboundPolicy`, validating the allowlist entries eagerly."""
    hosts: frozenset[str] | None = None
    if allowed_hosts is not None:
        if isinstance(allowed_hosts, str):
            raise TypeError("allowed_hosts must be a collection of hosts, not a string")
        normalized: set[str] = set()
        for entry in allowed_hosts:
            if entry.startswith("*."):
                normalized.add("*." + normalize_host(entry[2:]))
            else:
                normalized.add(normalize_host(entry))
        hosts = frozenset(normalized)
    ports = frozenset(allowed_ports)
    if any(not 0 < port < 65536 for port in ports):
        raise ValueError("allowed_ports must be in 1..65535")
    return OutboundPolicy(
        allowed_hosts=hosts,
        allow_private=allow_private,
        allow_loopback=allow_loopback,
        allow_http=allow_http,
        allowed_ports=ports,
        resolver=resolver,
    )
