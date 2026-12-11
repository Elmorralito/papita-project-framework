from __future__ import annotations

from decimal import Decimal
from typing import ClassVar

import pytest
from pydantic import Field, ValidationError

from papita.core.money import Percent
from papita.core.patch import PatchModel


class ProductPatch(PatchModel):
    not_clearable: ClassVar[frozenset[str]] = frozenset({"name"})

    name: str | None = Field(default=None, min_length=1)
    tax_percent: Percent | None = None
    notes: str | None = None


def test_absent_fields_are_unchanged() -> None:
    patch = ProductPatch.model_validate({"notes": "fragile"})
    assert patch.changes() == {"notes": "fragile"}
    assert patch.cleared() == frozenset()
    assert patch.is_set("notes")
    assert not patch.is_set("tax_percent")


def test_null_clears() -> None:
    patch = ProductPatch.model_validate({"tax_percent": None})
    assert patch.changes() == {"tax_percent": None}
    assert patch.cleared() == frozenset({"tax_percent"})


def test_apply_to() -> None:
    current = {"name": "Widget", "tax_percent": Decimal(19), "notes": "old"}
    patch = ProductPatch.model_validate({"tax_percent": None, "notes": "new"})
    assert patch.apply_to(current) == {"name": "Widget", "tax_percent": None, "notes": "new"}
    assert current["notes"] == "old"


def test_empty_body_rejected() -> None:
    with pytest.raises(ValidationError, match="At least one field"):
        ProductPatch.model_validate({})


def test_not_clearable_rejects_null_but_allows_values() -> None:
    with pytest.raises(ValidationError, match="cannot be cleared: name"):
        ProductPatch.model_validate({"name": None})
    assert ProductPatch.model_validate({"name": "Gadget"}).changes() == {"name": "Gadget"}


def test_unknown_fields_and_field_rules_are_enforced() -> None:
    with pytest.raises(ValidationError):
        ProductPatch.model_validate({"clear_tax_percent": True})
    with pytest.raises(ValidationError):
        ProductPatch.model_validate({"tax_percent": "150"})
