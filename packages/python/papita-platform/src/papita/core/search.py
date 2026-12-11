"""Header-search filter syntax shared across apps.

Supported tokens (case-insensitive keys), everything else is free text::

    author:me | author:<id>     created:>=2024-01-01 | created:<2024-02-01
    deleted:true | deleted:false

Filters only ever *narrow* results; authorization scoping is applied separately.
"""

from __future__ import annotations

import re
import shlex
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta

from papita.core.errors import BadRequestError

MAX_QUERY_LENGTH = 256
_DATE_FILTER = re.compile(r"^(?P<op>>=|<=|>|<|=)?(?P<date>\d{4}-\d{2}-\d{2})$")
_AUTHOR_KEYS = frozenset({"author", "by", "owner"})


class InvalidSearchQueryError(BadRequestError):
    """The search query could not be parsed."""

    code = "INVALID_SEARCH_QUERY"
    default_message = "The search query is invalid."


@dataclass(frozen=True, slots=True)
class DateBound:
    """A half-open UTC bound produced from a ``created:`` filter."""

    gte: datetime | None = None
    lt: datetime | None = None


@dataclass(frozen=True, slots=True)
class SearchQuery:
    """Parsed search query."""

    text: str = ""
    author: str | None = None
    author_is_me: bool = False
    created: DateBound | None = None
    deleted: bool | None = None
    unknown: dict[str, str] = field(default_factory=dict)


def _day_start(value: date) -> datetime:
    return datetime.combine(value, time.min, tzinfo=UTC)


def _parse_created(raw: str) -> DateBound:
    match = _DATE_FILTER.fullmatch(raw)
    if not match:
        raise InvalidSearchQueryError(details={"field": "created"})
    try:
        day = date.fromisoformat(match["date"])
    except ValueError as exc:
        raise InvalidSearchQueryError(details={"field": "created"}) from exc
    start, next_day = _day_start(day), _day_start(day + timedelta(days=1))
    op = match["op"] or "="
    return {
        ">=": DateBound(gte=start),
        ">": DateBound(gte=next_day),
        "<": DateBound(lt=start),
        "<=": DateBound(lt=next_day),
        "=": DateBound(gte=start, lt=next_day),
    }[op]


def _intersect(current: DateBound | None, new: DateBound) -> DateBound:
    """Combine two bounds so repeated ``created:`` filters only ever narrow.

    Raises:
        InvalidSearchQueryError: the filters contradict each other (empty range).
    """
    if current is None:
        return new
    lower = [b for b in (current.gte, new.gte) if b is not None]
    upper = [b for b in (current.lt, new.lt) if b is not None]
    bound = DateBound(gte=max(lower, default=None), lt=min(upper, default=None))
    if bound.gte is not None and bound.lt is not None and bound.gte >= bound.lt:
        raise InvalidSearchQueryError(
            "The created filters contradict each other.", details={"field": "created"}
        )
    return bound


def parse_search(query: str) -> SearchQuery:
    """Parse a raw header-search string."""
    if len(query) > MAX_QUERY_LENGTH:
        raise InvalidSearchQueryError(details={"max_length": MAX_QUERY_LENGTH})
    try:
        tokens = shlex.split(query)
    except ValueError as exc:
        raise InvalidSearchQueryError() from exc
    text: list[str] = []
    author: str | None = None
    me = False
    created: DateBound | None = None
    deleted: bool | None = None
    unknown: dict[str, str] = {}
    for token in tokens:
        key, sep, value = token.partition(":")
        if not sep or not value:
            text.append(token)
            continue
        key = key.lower()
        if key in _AUTHOR_KEYS:
            me = value.lower() == "me"
            author = None if me else value
        elif key == "created":
            created = _intersect(created, _parse_created(value))
        elif key == "deleted":
            if value.lower() not in {"true", "false"}:
                raise InvalidSearchQueryError(details={"field": "deleted"})
            deleted = value.lower() == "true"
        else:
            unknown[key] = value
    return SearchQuery(" ".join(text), author, me, created, deleted, unknown)


def escape_like(value: str, escape: str = "\\") -> str:
    """Escape ``%``, ``_`` and the escape char for use in ``LIKE ... ESCAPE``."""
    return value.replace(escape, escape * 2).replace("%", f"{escape}%").replace("_", f"{escape}_")
