from __future__ import annotations

import socket
from collections.abc import Callable, Iterable
from typing import Any

import pytest

type FakeResolver = Callable[[str, int], list[tuple[Any, ...]]]


def addrinfo(addresses: Iterable[str], port: int) -> list[tuple[Any, ...]]:
    infos: list[tuple[Any, ...]] = []
    for address in addresses:
        if ":" in address:
            infos.append((socket.AF_INET6, socket.SOCK_STREAM, 6, "", (address, port, 0, 0)))
        else:
            infos.append((socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port)))
    return infos


class StubResolver:
    """``getaddrinfo`` stand-in: answers from a table; each call pops the next answer if a list is queued."""

    def __init__(self, table: dict[str, list[str] | list[list[str]]] | None = None) -> None:
        self.table: dict[str, Any] = dict(table or {})
        self.calls: list[tuple[str, int]] = []

    def __call__(self, host: str, port: int) -> list[tuple[Any, ...]]:
        self.calls.append((host, port))
        answer = self.table.get(host)
        if answer is None:
            raise socket.gaierror(socket.EAI_NONAME, "unknown host")
        if answer and isinstance(answer[0], list):
            current = answer[0] if len(answer) == 1 else answer.pop(0)
            return addrinfo(current, port)
        return addrinfo(answer, port)


@pytest.fixture
def make_resolver() -> type[StubResolver]:
    return StubResolver


@pytest.fixture
def resolver() -> StubResolver:
    return StubResolver({"api.example.com": ["192.0.2.10"], "llm.example.internal": ["192.0.2.20"]})
