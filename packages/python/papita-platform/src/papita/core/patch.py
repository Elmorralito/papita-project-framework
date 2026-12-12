"""Partial updates with JSON Merge Patch semantics (RFC 7396).

A field left out of the body is unchanged and a field sent as ``null`` is cleared, so a schema
needs no ``clear_<field>`` flag next to each nullable column. Declare every field as optional
with a ``None`` default; list the ones that may be changed but never cleared in ``not_clearable``.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, ClassVar, Self

from pydantic import BaseModel, ConfigDict, model_validator


class PatchModel(BaseModel):
    """Base for PATCH bodies; rejects empty bodies, unknown fields and nulls on ``not_clearable``.

    Example::

        class ProductPatch(PatchModel):
            not_clearable: ClassVar[frozenset[str]] = frozenset({"name"})

            name: str | None = Field(default=None, min_length=1)
            tax_percent: Percent | None = None
    """

    model_config = ConfigDict(extra="forbid")

    not_clearable: ClassVar[frozenset[str]] = frozenset()

    @model_validator(mode="after")
    def _check_fields(self) -> Self:
        if not self.model_fields_set:
            raise ValueError("At least one field must be provided.")
        sent = self.not_clearable & self.model_fields_set
        nulled = sorted(name for name in sent if getattr(self, name) is None)
        if nulled:
            raise ValueError(f"These fields cannot be cleared: {', '.join(nulled)}.")
        return self

    def changes(self) -> dict[str, Any]:
        """The fields that were sent, with ``None`` for the ones to clear."""
        return self.model_dump(include=set(self.model_fields_set))

    def cleared(self) -> frozenset[str]:
        """Names of the fields sent as ``null``."""
        return frozenset(name for name in self.model_fields_set if getattr(self, name) is None)

    def is_set(self, name: str) -> bool:
        """True when ``name`` was present in the body (including as ``null``)."""
        return name in self.model_fields_set

    def apply_to(self, current: Mapping[str, Any]) -> dict[str, Any]:
        """A copy of ``current`` with the changes applied."""
        return {**current, **self.changes()}
