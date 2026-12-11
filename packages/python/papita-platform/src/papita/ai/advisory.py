"""Advisory wrapper for AI output: a model suggests, a human (or rule) decides.

Every model output is wrapped in an :class:`AdvisoryResult` whose ``advisory`` flag is
always ``True``. The only way to obtain something an application may act on is
:meth:`AdvisoryResult.accept`, which records *who* accepted it and *why* and returns an
:class:`AcceptedResult`. ``AcceptedResult`` cannot be constructed directly, so code
paths that finalise a business action can require it in their signature::

    def apply_suggestion(change: AcceptedResult[Change]) -> None: ...

    suggestion = AdvisoryResult.from_response(response, parse_change(response.text))
    apply_suggestion(suggestion.accept(by=principal.subject, reason="reviewed in the UI"))
"""

from __future__ import annotations

import math
import re
from dataclasses import InitVar, dataclass, field
from datetime import UTC, datetime
from typing import Literal

from papita.ai.models import AIResponse

MAX_ACCEPTED_BY_CHARS = 256
MAX_REASON_CHARS = 1000

_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\u061c\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff]")
_ACCEPT_TOKEN = object()


def _now() -> datetime:
    return datetime.now(UTC)


def _audit_text(value: str, *, name: str, max_chars: int) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{name} must be a string")
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(f"{name} must not be blank")
    if _CONTROL.search(cleaned):
        raise ValueError(f"{name} must not contain control or bidi characters")
    if len(cleaned) > max_chars:
        raise ValueError(f"{name} must be at most {max_chars} characters")
    return cleaned


@dataclass(frozen=True, slots=True)
class AdvisoryResult[T]:
    """A model suggestion that must not be acted on until accepted.

    Attributes:
        value: The (parsed) suggestion. Excluded from ``repr``.
        adapter: Adapter that produced it, for audit.
        model: Model that produced it, for audit.
        rationale: Optional model-provided explanation (untrusted). Excluded from ``repr``.
        confidence: Optional model-reported confidence in ``[0, 1]`` (untrusted).
        created_at: When the suggestion was produced.
        advisory: Always ``True``; cannot be set by callers.
    """

    value: T = field(repr=False)
    adapter: str | None = None
    model: str | None = None
    rationale: str | None = field(default=None, repr=False)
    confidence: float | None = None
    created_at: datetime = field(default_factory=_now)
    advisory: Literal[True] = field(default=True, init=False)

    def __post_init__(self) -> None:
        if self.confidence is not None and (
            not math.isfinite(self.confidence) or not 0.0 <= self.confidence <= 1.0
        ):
            raise ValueError("confidence must be within [0, 1]")

    @classmethod
    def from_response[U](
        cls,
        response: AIResponse,
        value: U,
        *,
        rationale: str | None = None,
        confidence: float | None = None,
    ) -> AdvisoryResult[U]:
        """Wrap ``value`` parsed from ``response``, recording adapter and model."""
        return AdvisoryResult(
            value=value,
            adapter=response.adapter,
            model=response.model,
            rationale=rationale,
            confidence=confidence,
        )

    def accept(self, by: str, reason: str) -> AcceptedResult[T]:
        """Record an explicit human or rule-based decision to act on this suggestion.

        Args:
            by: Identifier of the accepting principal or rule (e.g. a user subject).
            reason: Why the suggestion was accepted; kept for the audit trail.

        Raises:
            ValueError: ``by`` or ``reason`` is blank, too long or contains control
                characters.
        """
        return AcceptedResult(
            value=self.value,
            accepted_by=_audit_text(by, name="by", max_chars=MAX_ACCEPTED_BY_CHARS),
            reason=_audit_text(reason, name="reason", max_chars=MAX_REASON_CHARS),
            suggestion=self,
            _token=_ACCEPT_TOKEN,
        )


@dataclass(frozen=True, slots=True)
class AcceptedResult[T]:
    """An AI suggestion that a named principal or rule explicitly accepted.

    Only :meth:`AdvisoryResult.accept` can create instances.

    Attributes:
        value: The accepted value. Excluded from ``repr``.
        accepted_by: Who (or which rule) accepted it.
        reason: Why it was accepted.
        suggestion: The original advisory result.
        accepted_at: When it was accepted.
        advisory: Always ``False``.
    """

    value: T = field(repr=False)
    accepted_by: str
    reason: str
    suggestion: AdvisoryResult[T] = field(repr=False)
    accepted_at: datetime = field(default_factory=_now)
    _token: InitVar[object] = None
    advisory: Literal[False] = field(default=False, init=False)

    def __post_init__(self, _token: object) -> None:
        # An InitVar is not copied by dataclasses.replace(), so replace() cannot forge one either.
        if _token is not _ACCEPT_TOKEN:
            raise TypeError("AcceptedResult can only be created by AdvisoryResult.accept()")
