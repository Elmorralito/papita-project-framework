"""Prometheus metrics (extra ``metrics``).

Serve metrics on a dedicated port (default) so ingress never exposes them; a Prometheus outside
the cluster can scrape them through the Kubernetes API service proxy.
"""

from __future__ import annotations

from typing import Any

from papita.core._optional import require


class RequestMetrics:
    """HTTP request counter + latency histogram labelled by method/route/status."""

    def __init__(self, *, namespace: str = "papita", registry: Any | None = None) -> None:
        prom = require("prometheus_client", extra="metrics")
        self.registry = registry if registry is not None else prom.CollectorRegistry(auto_describe=True)
        self.requests = prom.Counter(
            "http_requests_total",
            "HTTP requests",
            ["method", "route", "status"],
            namespace=namespace,
            registry=self.registry,
        )
        self.latency = prom.Histogram(
            "http_request_duration_seconds",
            "HTTP request latency",
            ["method", "route"],
            namespace=namespace,
            registry=self.registry,
        )

    def observe(self, method: str, route: str, status: int, seconds: float) -> None:
        """Record one request."""
        self.requests.labels(method, route, str(status)).inc()
        self.latency.labels(method, route).observe(seconds)

    def render(self) -> tuple[bytes, str]:
        """Exposition payload and content type."""
        prom = require("prometheus_client", extra="metrics")
        return prom.generate_latest(self.registry), prom.CONTENT_TYPE_LATEST

    def start_server(self, port: int, addr: str = "0.0.0.0") -> None:  # noqa: S104 - pod-local port
        """Serve ``/metrics`` on a dedicated port (not routed by ingress)."""
        prom = require("prometheus_client", extra="metrics")
        prom.start_http_server(port, addr=addr, registry=self.registry)
