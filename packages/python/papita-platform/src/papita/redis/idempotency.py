"""Redis implementation of :class:`papita.core.idempotency.IdempotencyStore`.

One key per scope (``<root>:tenant:<id>:idempotency:<digest of scope>``) holds either a
pending marker (``P|<request hash>|<claim id>``) or the completed response
(``D|<request hash>|<json>``):

* ``begin`` atomically claims the scope (pending marker with a fresh random claim id and
  a short TTL) or reads the record. A different request hash raises
  ``IdempotencyKeyReusedError``; a pending record with the same hash raises
  ``IdempotencyInProgressError``; a completed record is replayed. ``begin_claim`` does the
  same and also returns the claim id.
* ``complete`` stores the response for ``ttl_seconds`` and never overwrites a completed
  record. Given a ``claim_id`` it only replaces that exact claim (or an expired one).
* ``abandon`` deletes a pending marker so the client may retry after a failure, but only
  when it is still the caller's claim: a late failure of an execution whose claim already
  expired can never release a newer execution's claim.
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
import secrets
from collections.abc import Callable
from typing import Any, cast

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
CLAIM_ID_PATTERN = re.compile(r"[A-Za-z0-9_-]{16,64}")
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

# ARGV[4] == '1': ARGV[3] is the exact pending marker to replace; otherwise it is the
# 'P|<hash>|' prefix of any claim for the same request.
_COMPLETE = LuaScript(
    """
local raw = redis.call('GET', KEYS[1])
if raw then
  if string.sub(raw, 1, 2) == 'D|' then return 0 end
  if ARGV[4] == '1' then
    if raw ~= ARGV[3] then return -1 end
  elseif string.sub(raw, 1, #ARGV[3]) ~= ARGV[3] then
    return -1
  end
end
redis.call('SET', KEYS[1], ARGV[1], 'PX', ARGV[2])
return 1
"""
)

_ABANDON = LuaScript(
    """
if redis.call('GET', KEYS[1]) ~= ARGV[1] then return 0 end
redis.call('DEL', KEYS[1])
return 1
"""
)


def _check_hash(req_hash: str) -> str:
    if not REQUEST_HASH_PATTERN.fullmatch(req_hash):
        raise ValueError("req_hash must be 1-256 chars of [A-Za-z0-9+/=_.:-]")
    return req_hash


def _check_claim_id(claim_id: str) -> str:
    if not isinstance(claim_id, str) or not CLAIM_ID_PATTERN.fullmatch(claim_id):
        raise ValueError("claim_id must be 16-64 chars of [A-Za-z0-9_-]")
    return claim_id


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
        stored, _ = self.begin_claim(scope, req_hash)
        return stored

    def begin_claim(self, scope: IdempotencyScope, req_hash: str) -> tuple[StoredResponse | None, str | None]:
        """Like :meth:`begin`, also returning the id of the new claim.

        Args:
            scope: The idempotency scope.
            req_hash: Hash of the request (see :func:`papita.core.idempotency.request_hash`).

        Returns:
            ``(None, claim_id)`` when the scope was claimed, or ``(response, None)`` when a
            completed response is replayed. Pass ``claim_id`` to :meth:`complete` and
            :meth:`abandon`.

        Raises:
            IdempotencyKeyReusedError: The scope holds a different request.
            IdempotencyInProgressError: The same request is still executing.
            ServiceUnavailableError: Redis is unavailable.
        """
        _check_hash(req_hash)
        claim_id = secrets.token_urlsafe(16)
        pending = f"{_PENDING}|{req_hash}|{claim_id}"
        try:
            raw = as_text(
                _BEGIN(self._client, [self._key(scope)], [pending, self.pending_ttl_seconds * 1000])
            )
        except RedisError as exc:
            logger.warning("idempotency begin failed", extra={"error_type": type(exc).__name__})
            raise ServiceUnavailableError() from exc
        if raw is None:
            return None, claim_id
        state, _, rest = raw.partition("|")
        stored_hash, _, payload = rest.partition("|")
        if stored_hash != req_hash:
            raise IdempotencyKeyReusedError()
        if state != _DONE:
            raise IdempotencyInProgressError()
        try:
            data: dict[str, Any] = json.loads(payload)
            return (
                StoredResponse(
                    status_code=int(data["status_code"]),
                    body=data.get("body"),
                    headers=dict(data.get("headers") or {}),
                ),
                None,
            )
        except (TypeError, ValueError, KeyError) as exc:
            logger.warning("idempotency record unreadable", extra={"error_type": type(exc).__name__})
            raise IdempotencyInProgressError() from exc

    def complete(
        self,
        scope: IdempotencyScope,
        req_hash: str,
        response: StoredResponse,
        *,
        claim_id: str | None = None,
    ) -> None:
        """Store ``response`` for replay.

        Without ``claim_id`` (the core :class:`~papita.core.idempotency.IdempotencyStore`
        call) any pending claim for the same ``req_hash`` is replaced. With ``claim_id``
        only that exact claim is, so a stale execution cannot complete a newer one. A
        missing (expired) claim is still completed; a completed record is never replaced.

        Args:
            scope: The idempotency scope.
            req_hash: Hash of the request.
            response: Response to replay.
            claim_id: The id returned by :meth:`begin_claim`.

        Raises:
            TypeError: The body is not JSON-serialisable.
            ValueError: ``req_hash`` or ``claim_id`` is malformed.
        """
        _check_hash(req_hash)
        if claim_id is None:
            expected, exact = f"{_PENDING}|{req_hash}|", "0"
        else:
            expected, exact = f"{_PENDING}|{req_hash}|{_check_claim_id(claim_id)}", "1"
        payload = json.dumps(
            {"status_code": response.status_code, "body": response.body, "headers": dict(response.headers)},
            separators=(",", ":"),
            ensure_ascii=False,
        )
        record = f"{_DONE}|{req_hash}|{payload}"
        try:
            result = int(
                _COMPLETE(
                    self._client, [self._key(scope)], [record, self.ttl_seconds * 1000, expected, exact]
                )
            )
        except RedisError as exc:
            logger.warning("idempotency complete failed", extra={"error_type": type(exc).__name__})
            return
        if result < 0:
            logger.warning("idempotency complete skipped: scope claimed by a different request")

    def abandon(self, scope: IdempotencyScope, req_hash: str, claim_id: str) -> bool:
        """Release the pending claim ``claim_id`` for ``req_hash``, if it is still held.

        Completed records and other executions' claims are never removed.

        Args:
            scope: The idempotency scope.
            req_hash: Hash of the request.
            claim_id: The id returned by :meth:`begin_claim`.

        Returns:
            Whether the claim was released; Redis errors are logged and reported as
            ``False``.

        Raises:
            ValueError: ``req_hash`` or ``claim_id`` is malformed.
        """
        pending = f"{_PENDING}|{_check_hash(req_hash)}|{_check_claim_id(claim_id)}"
        try:
            return int(_ABANDON(self._client, [self._key(scope)], [pending])) == 1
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

    Returns ``(response, replayed)``. If ``execute`` raises, this call's own pending claim
    is abandoned so a retry can run, and the original exception propagates.
    """
    stored, claim_id = store.begin_claim(scope, req_hash)
    if claim_id is None:
        return cast(StoredResponse, stored), True
    try:
        response = execute()
    except BaseException:
        store.abandon(scope, req_hash, claim_id)
        raise
    store.complete(scope, req_hash, response, claim_id=claim_id)
    return response, False
