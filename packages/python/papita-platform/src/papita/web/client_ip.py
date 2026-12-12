"""Client IP resolution that only trusts ``X-Forwarded-For`` from known proxies."""

from __future__ import annotations

import ipaddress
from collections.abc import Iterable

IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network


def _parse_ip(value: str | None) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    if not value:
        return None
    try:
        return ipaddress.ip_address(value.strip().strip("[]"))
    except ValueError:
        return None


class TrustedProxies:
    """Resolves the originating client IP.

    ``X-Forwarded-For`` is read right-to-left and the first hop that is *not* a trusted
    proxy is the client. If the immediate peer is not trusted the header is ignored, so a
    client cannot spoof its identity (and get a fresh rate-limit bucket).
    """

    def __init__(self, cidrs: Iterable[str] = ()) -> None:
        self._networks: tuple[IPNetwork, ...] = tuple(
            ipaddress.ip_network(cidr, strict=False) for cidr in cidrs
        )

    def is_trusted(self, host: str | None) -> bool:
        """True when ``host`` falls inside a trusted proxy network."""
        addr = _parse_ip(host)
        return addr is not None and any(addr in net for net in self._networks)

    def client_ip(self, peer: str | None, forwarded_for: str | None) -> str | None:
        """Return the client IP for a request from ``peer`` carrying ``forwarded_for``."""
        if not forwarded_for or not self.is_trusted(peer):
            return peer
        hops = [hop.strip() for hop in forwarded_for.split(",") if hop.strip()]
        for hop in reversed(hops):
            addr = _parse_ip(hop)
            if addr is None:
                return peer
            if not self.is_trusted(hop):
                return str(addr)
        return str(_parse_ip(hops[0])) if hops else peer
