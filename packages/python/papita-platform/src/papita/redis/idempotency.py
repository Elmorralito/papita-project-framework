"""Redis implementation of :class:`papita.core.idempotency.IdempotencyStore`.

One key per scope (``<root>:tenant:<id>:idempotency:<digest of scope>``) holds either a
pending marker or the completed response, each prefixed with the request hash:

* ``begin`` atomically claims the scope (pending marker, short TTL) or reads the record.
  A different request hash raises ``IdempotencyKeyReusedError``; a pending record with the
  same hash raises ``IdempotencyInProgressError``; a completed record is replayed.
* ``complete`` stores the response for ``ttl_seconds`` and never overwrites a completed
  record.
* ``abandon`` deletes a pending marker so the client may retry after a failure.
  :func:`papita.core.idempotency.run_idempotent` does not call it (the Postgres store
  releases its lock by rolling back), so prefer :func:`run_idempotent_releasing` here;
  otherwise a failed request blocks retries until ``pending_ttl_seconds`` elapses.

Unlike the Postgres store, the response is not committed with the domain write. Redis
errors in ``begin`` raise ``ServiceUnavailableError`` instead of proceeding without the
lock (which could execute a side effect twice). An error in ``complete`` is logged and
swallowed: the operation already happened, and the pending marker still blocks
duplicates until it expires.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable
from typing import Any

from papita.core.errors import ServiceUnavailableError
from papita.core.idempotency import (
    IdempotencyInProgressError,
    IdempotencyKeyReusedError,
    IdempotencyScope,
    StoredResponse,
)
from papita.redis._client import LuaScript, RedisClient, RedisError, as_text
from papita.redis.keys import KeyBuilder, digest_segment

logger = logging.getLogger(__name__)

REQUEST_HASH_PATTERN = re.compile(r"[A-Za-z0-9+/=_.:-]{1,256}")
_PENDING = "P"
_DONE = "D"

_BEGIN = LuaScript(
    """
local raw = redis.call('GET', KEYS[1])
if raw then return raw end
redis.call('SET', KEYS[1], ARGV[1], 'PX', ARGV[2])
return false
"""
)

_COMPLETE = LuaScript(
    """
local raw = redis.call('GET', KEYS[1])
if raw then
  if string.sub(raw, 1, 2) == 'D|' then return 0 end
  local expected = 'P|' .. ARGV[3] .. '|'
  if string.sub(raw, 1, #expected) ~= expected then return -1 end
end
redis.call('SET', KEYS[1], ARGV[1], 'PX', ARGV[2])
return 1
"""
)

_ABANDON = LuaScript(
    """
local raw = redis.call('GET', KEYS[1])
if not raw or string.sub(raw, 1, 2) ~= 'P|' then return 0 end
if ARGV[1] ~= '' then
  local expected = 'P|' .. ARGV[1] .. '|'
  if string.sub(raw, 1, #expected) ~= expected then return 0 end
end
redis.call('DEL', KEYS[1])
return 1
"""
)


def _check_hash(req_hash: str) -> str:
    if not REQUEST_HASH_PATTERN.fullmatch(req_hash):
        raise ValueError("req_hash must be 1-256 chars of [A-Za-z0-9+/=_.:-]")
    return req_hash


class RedisIdempotencyStore:
    """:class:`~papita.core.idempotency.IdempotencyStore` backed by Redis.

    Args:
        client: Redis client (use the security-state database; see :mod:`papita.redis`).
        keys: Key builder for this deployment.
        ttl_seconds: How long a completed response is replayable.
        pending_ttl_seconds: How long an in-flight claim blocks duplicates; set it above
            the slowest expected execution time.
    """

    def __init__(
        self,
        client: RedisClient,
        keys: KeyBuilder,
        ttl_seconds: int = 86_400,
        pending_ttl_seconds: int = 120,
    ) -> None:
        if pending_ttl_seconds < 1 or ttl_seconds < pending_ttl_seconds:
            raise ValueError("require 1 <= pending_ttl_seconds <= ttl_seconds")
        self._client = client
        self._keys = keys
        self.ttl_seconds = ttl_seconds
        self.pending_ttl_seconds = pending_ttl_seconds

    def _key(self, scope: IdempotencyScope) -> str:
        return self._keys.tenant(scope.tenant_id, "idempotency", digest_segment(scope.lock_name()))

    def begin(self, scope: IdempotencyScope, req_hash: str) -> StoredResponse | None:
        """Claim ``scope`` (``None``), replay its stored response, or raise a conflict."""
        _check_hash(req_hash)
        pending = f"{_PENDING}|{req_hash}|"
        try:
            raw = as_text(
                _BEGIN(self._client, [self._key(scope)], [pending, self.pending_ttl_seconds * 1000])
            )
        except RedisError as exc:
            logger.warning("idempotency begin failed", extra={"error_type": type(exc).__name__})
            raise ServiceUnavailableError() from exc
        if raw is None:
            return None
        state, _, rest = raw.partition("|")
        stored_hash, _, payload = rest.partition("|")
        if stored_hash != req_hash:
            raise IdempotencyKeyReusedError()
        if state != _DONE:
            raise IdempotencyInProgressError()
        try:
            data: dict[str, Any] = json.loads(payload)
            return StoredResponse(
                status_code=int(data["status_code"]),
                body=data.get("body"),
                headers=dict(data.get("headers") or {}),
            )
        except (TypeError, ValueError, KeyError) as exc:
            logger.warning("idempotency record unreadable", extra={"error_type": type(exc).__name__})
            raise IdempotencyInProgressError() from exc

    def complete(self, scope: IdempotencyScope, req_hash: str, response: StoredResponse) -> None:
        """Store ``response`` for replay (``TypeError`` if the body is not JSON-serialisable)."""
        _check_hash(req_hash)
        payload = json.dumps(
            {"status_code": response.status_code, "body": response.body, "headers": dict(response.headers)},
            separators=(",", ":"),
            ensure_ascii=False,
        )
        record = f"{_DONE}|{req_hash}|{payload}"
        try:
            result = int(
                _COMPLETE(self._client, [self._key(scope)], [record, self.ttl_seconds * 1000, req_hash])
            )
        except RedisError as exc:
            logger.warning("idempotency complete failed", extra={"error_type": type(exc).__name__})
            return
        if result < 0:
            logger.warning("idempotency complete skipped: scope claimed by a different request")

    def abandon(self, scope: IdempotencyScope, req_hash: str | None = None) -> bool:
        """Release a pending claim (only if its hash matches ``req_hash``, when given).

        Completed records are never removed. Returns whether a claim was released;
        Redis errors are logged and reported as ``False``.
        """
        expected = "" if req_hash is None else _check_hash(req_hash)
        try:
            return int(_ABANDON(self._client, [self._key(scope)], [expected])) == 1
        except RedisError as exc:
            logger.warning("idempotency abandon failed", extra={"error_type": type(exc).__name__})
            return False


def run_idempotent_releasing(
    store: RedisIdempotencyStore,
    scope: IdempotencyScope,
    req_hash: str,
    execute: Callable[[], StoredResponse],
) -> tuple[StoredResponse, bool]:
    """Like :func:`papita.core.idempotency.run_idempotent`, releasing the claim on failure.

    Returns ``(response, replayed)``. If ``execute`` raises, the pending claim is
    abandoned so a retry can run, and the original exception propagates.
    """
    stored = store.begin(scope, req_hash)
    if stored is not None:
        return stored, True
    try:
        response = execute()
    except BaseException:
        store.abandon(scope, req_hash)
        raise
    store.complete(scope, req_hash, response)
    return response, False
