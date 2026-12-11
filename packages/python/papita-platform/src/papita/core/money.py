"""Exact money arithmetic for priced lines and document totals (stdlib ``Decimal`` only).

Amounts are ``Decimal``; floats are rejected so binary rounding never reaches a total. A
:class:`PricedLine` always stores the gross (pre-discount) unit price and derives the net price,
so correcting a discount never discounts twice. Rounding is ``ROUND_HALF_UP`` unless overridden.
"""

from __future__ import annotations

import dataclasses
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Annotated, Literal

from pydantic import Field

from papita.core.errors import BadRequestError

ZERO = Decimal(0)
HUNDRED = Decimal(100)
MAX_INPUT_LENGTH = 64
MAX_PLACES = 12

type DecimalInput = Decimal | int | str

Percent = Annotated[Decimal, Field(ge=0, le=100, max_digits=5, decimal_places=2)]
"""Pydantic field type for a 0..100 percent with two decimal places (fits ``NUMERIC(5, 2)``)."""


class InvalidAmountError(BadRequestError, ValueError):
    """A number could not be read under the given format, or is out of range."""

    code = "INVALID_AMOUNT"
    default_message = "The amount is invalid."


def to_decimal(value: DecimalInput, *, name: str = "value") -> Decimal:
    """Coerce ``value`` to a finite ``Decimal``; floats and bools are rejected."""
    if isinstance(value, (bool, float)):
        raise TypeError(f"{name} must be a Decimal, int or str, not {type(value).__name__}.")
    try:
        result = value if isinstance(value, Decimal) else Decimal(value)
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise InvalidAmountError(f"{name} is not a number.") from exc
    if not result.is_finite():
        raise InvalidAmountError(f"{name} must be finite.")
    return result


def check_percent(value: DecimalInput, *, name: str = "percent") -> Decimal:
    """Return ``value`` as a ``Decimal`` in ``[0, 100]``."""
    result = to_decimal(value, name=name)
    if not ZERO <= result <= HUNDRED:
        raise InvalidAmountError(f"{name} must be between 0 and 100.")
    return result


def quantize(value: Decimal, places: int, rounding: str = ROUND_HALF_UP) -> Decimal:
    """Round ``value`` to ``places`` decimal places."""
    if not 0 <= places <= MAX_PLACES:
        raise ValueError(f"places must be between 0 and {MAX_PLACES}.")
    return value.quantize(Decimal(1).scaleb(-places), rounding=rounding)


_SPACES = frozenset({" ", "\u00a0", "\u202f"})
_SEPARATORS = frozenset({".", ",", "'", "\u2019", *_SPACES})


def parse_decimal(
    text: str,
    *,
    decimal_separator: Literal[".", ","] = ".",
    group_separator: str | None = None,
    allow_negative: bool = False,
    max_fraction_digits: int = MAX_PLACES,
) -> Decimal:
    """Read ``text`` under an explicit number format; never guesses which separator is which.

    With ``group_separator`` set, groups must be well formed (``1.234.567``, not ``12.34``). When
    it is a space, any of space, no-break space and narrow no-break space is accepted.
    Exponents, ``NaN``, currency symbols and stray characters are rejected; strip symbols first.
    """
    if decimal_separator not in {".", ","}:
        raise ValueError("decimal_separator must be '.' or ','.")
    if group_separator is not None and (
        group_separator not in _SEPARATORS or group_separator == decimal_separator
    ):
        raise ValueError("group_separator must be a supported separator different from decimal_separator.")
    raw = text.strip() if isinstance(text, str) else ""
    if not raw or len(raw) > MAX_INPUT_LENGTH:
        raise InvalidAmountError()
    negative = raw.startswith("-")
    if negative:
        if not allow_negative:
            raise InvalidAmountError("Negative amounts are not allowed.")
        raw = raw[1:]
    whole, sep, fraction = raw.partition(decimal_separator)
    if sep and (not fraction.isdigit() or not fraction.isascii() or len(fraction) > max_fraction_digits):
        raise InvalidAmountError()
    if group_separator in _SPACES:
        for space in _SPACES:
            whole = whole.replace(space, group_separator)
    if group_separator is not None and group_separator in whole:
        groups = whole.split(group_separator)
        head_ok = 1 <= len(groups[0]) <= 3
        if not head_ok or any(len(group) != 3 for group in groups[1:]):
            raise InvalidAmountError()
        whole = "".join(groups)
    if not whole.isdigit() or not whole.isascii():
        raise InvalidAmountError()
    value = Decimal(f"{whole}.{fraction}" if sep else whole)
    return -value if negative else value


_PERCENT_SUFFIX = re.compile(r"\s*%$")


def parse_percent(text: str, *, decimal_separator: Literal[".", ","] = ".") -> Decimal:
    """Read ``19``, ``19%`` or ``0,00 %`` as a percent in ``[0, 100]``."""
    raw = _PERCENT_SUFFIX.sub("", text.strip()) if isinstance(text, str) else ""
    return check_percent(parse_decimal(raw, decimal_separator=decimal_separator, max_fraction_digits=4))


@dataclass(frozen=True, slots=True)
class Tolerance:
    """How far an actual amount may drift from an expected one.

    The bound is ``|expected| * relative``, raised to ``absolute`` once ``|expected|`` reaches
    ``absolute_from`` (so a small amount is not swallowed by a fixed rounding allowance).
    """

    relative: Decimal = Decimal("0.01")
    absolute: Decimal = ZERO
    absolute_from: Decimal = ZERO

    def __post_init__(self) -> None:
        for name in ("relative", "absolute", "absolute_from"):
            value = to_decimal(getattr(self, name), name=name)
            if value < 0:
                raise ValueError(f"{name} must not be negative.")
            object.__setattr__(self, name, value)

    def bound(self, expected: Decimal) -> Decimal:
        """Largest allowed difference from ``expected``."""
        magnitude = abs(expected)
        bound = magnitude * self.relative
        return max(bound, self.absolute) if magnitude >= self.absolute_from else bound

    def allows(self, actual: Decimal, expected: Decimal) -> bool:
        """True when ``actual`` is within the bound of ``expected``."""
        return abs(actual - expected) <= self.bound(expected)


@dataclass(frozen=True, slots=True)
class PricedLine:
    """One priced line: quantity x gross unit price, less a percent discount, plus a percent tax.

    ``net_unit_price`` keeps ``unit_places``; money results keep ``places``. The tax is computed on
    the rounded net subtotal and ``total`` is ``net_subtotal + tax_amount``.
    """

    quantity: Decimal
    unit_price: Decimal
    discount_percent: Decimal = ZERO
    tax_percent: Decimal = ZERO
    places: int = 2
    unit_places: int = 6
    rounding: str = ROUND_HALF_UP

    def __post_init__(self) -> None:
        quantity = to_decimal(self.quantity, name="quantity")
        unit_price = to_decimal(self.unit_price, name="unit_price")
        if quantity < 0 or unit_price < 0:
            raise InvalidAmountError("quantity and unit_price must not be negative.")
        object.__setattr__(self, "quantity", quantity)
        object.__setattr__(self, "unit_price", unit_price)
        discount = check_percent(self.discount_percent, name="discount_percent")
        object.__setattr__(self, "discount_percent", discount)
        object.__setattr__(self, "tax_percent", check_percent(self.tax_percent, name="tax_percent"))
        for name in ("places", "unit_places"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= MAX_PLACES:
                raise ValueError(f"{name} must be an integer between 0 and {MAX_PLACES}.")

    @classmethod
    def from_net_unit_price(
        cls,
        quantity: DecimalInput,
        net_unit_price: DecimalInput,
        *,
        discount_percent: DecimalInput = ZERO,
        tax_percent: DecimalInput = ZERO,
        places: int = 2,
        unit_places: int = 6,
    ) -> PricedLine:
        """Build a line from a source that stores the already-discounted unit price."""
        discount = check_percent(discount_percent, name="discount_percent")
        if discount == HUNDRED:
            raise InvalidAmountError("The gross price cannot be recovered from a 100% discount.")
        net = to_decimal(net_unit_price, name="net_unit_price")
        gross = quantize(net * HUNDRED / (HUNDRED - discount), unit_places)
        tax = check_percent(tax_percent, name="tax_percent")
        return cls(to_decimal(quantity, name="quantity"), gross, discount, tax, places, unit_places)

    def _money(self, value: Decimal) -> Decimal:
        return quantize(value, self.places, self.rounding)

    @property
    def net_unit_price(self) -> Decimal:
        """Unit price after the discount."""
        net = self.unit_price * (HUNDRED - self.discount_percent) / HUNDRED
        return quantize(net, self.unit_places, self.rounding)

    @property
    def gross_subtotal(self) -> Decimal:
        """Quantity x gross unit price."""
        return self._money(self.quantity * self.unit_price)

    @property
    def net_subtotal(self) -> Decimal:
        """Quantity x net unit price."""
        return self._money(self.quantity * self.net_unit_price)

    @property
    def discount_amount(self) -> Decimal:
        """Gross subtotal minus net subtotal."""
        return self.gross_subtotal - self.net_subtotal

    @property
    def tax_amount(self) -> Decimal:
        """Tax on the net subtotal."""
        return self._money(self.net_subtotal * self.tax_percent / HUNDRED)

    @property
    def total(self) -> Decimal:
        """Net subtotal plus tax."""
        return self.net_subtotal + self.tax_amount

    def with_changes(
        self,
        *,
        quantity: DecimalInput | None = None,
        unit_price: DecimalInput | None = None,
        discount_percent: DecimalInput | None = None,
        tax_percent: DecimalInput | None = None,
    ) -> PricedLine:
        """Apply corrections; ``None`` keeps a value. ``unit_price`` is the gross price."""
        return dataclasses.replace(
            self,
            quantity=self.quantity if quantity is None else to_decimal(quantity, name="quantity"),
            unit_price=self.unit_price if unit_price is None else to_decimal(unit_price, name="unit_price"),
            discount_percent=self.discount_percent
            if discount_percent is None
            else to_decimal(discount_percent),
            tax_percent=self.tax_percent if tax_percent is None else to_decimal(tax_percent),
        )


ReadingKind = Literal["plain", "tax", "discount", "discount_and_tax"]


@dataclass(frozen=True, slots=True)
class LineReading:
    """One (discount, tax) interpretation of a line that reconciles with its printed total."""

    discount_percent: Decimal | None
    tax_percent: Decimal | None
    expected_total: Decimal
    difference: Decimal

    @property
    def kind(self) -> ReadingKind:
        """Which percents this reading uses."""
        if self.discount_percent is None:
            return "plain" if self.tax_percent is None else "tax"
        return "discount" if self.tax_percent is None else "discount_and_tax"

    def _sort_key(self) -> tuple[bool, bool, Decimal, Decimal]:
        return (
            self.discount_percent is not None,
            self.tax_percent is not None,
            self.discount_percent or ZERO,
            self.tax_percent or ZERO,
        )


DEFAULT_TOLERANCE = Tolerance(Decimal("0.01"), Decimal(1), HUNDRED)
DEFAULT_DISCOUNT_TOLERANCE = Tolerance(Decimal("0.001"), Decimal(1))


def explain_line_total(
    gross_subtotal: DecimalInput,
    printed_total: DecimalInput,
    *,
    discount_candidates: Iterable[DecimalInput] = (),
    tax_candidates: Iterable[DecimalInput] = (),
    tolerance: Tolerance = DEFAULT_TOLERANCE,
    discount_tolerance: Tolerance = DEFAULT_DISCOUNT_TOLERANCE,
    max_discount: DecimalInput = Decimal(50),
) -> list[LineReading]:
    """Every reading under which ``gross_subtotal`` reconciles with ``printed_total``, simplest first.

    Readings that use a discount are held to ``discount_tolerance``, which should be tighter: a
    discount combined with a tax rate can otherwise match a neighbouring total by chance. The order
    is: no percent, tax only, discount, discount and tax; ties go to the smaller percent.
    """
    gross = to_decimal(gross_subtotal, name="gross_subtotal")
    printed = to_decimal(printed_total, name="printed_total")
    discount_cap = check_percent(max_discount, name="max_discount")
    taxes = sorted({rate for rate in map(to_decimal, tax_candidates) if ZERO < rate <= HUNDRED})
    discounts = sorted({rate for rate in map(to_decimal, discount_candidates) if ZERO < rate <= discount_cap})

    readings: list[LineReading] = []

    def consider(discount: Decimal | None, tax: Decimal | None, rule: Tolerance) -> None:
        factor = (HUNDRED - (discount or ZERO)) / HUNDRED * (1 + (tax or ZERO) / HUNDRED)
        expected = gross * factor
        if rule.allows(printed, expected):
            readings.append(LineReading(discount, tax, expected, printed - expected))

    consider(None, None, tolerance)
    for tax in taxes:
        consider(None, tax, tolerance)
    for discount in discounts:
        consider(discount, None, discount_tolerance)
        for tax in taxes:
            consider(discount, tax, discount_tolerance)
    return sorted(readings, key=LineReading._sort_key)


def single_remaining_percent(
    percents: Sequence[DecimalInput], *, exclude: DecimalInput | None = None
) -> Decimal | None:
    """The one non-zero percent left after setting ``exclude`` aside, ``0`` if only zeros remain.

    Returns ``None`` when nothing remains or when two different non-zero percents remain, since
    neither can be told apart from the other.
    """
    excluded = None if exclude is None else to_decimal(exclude)
    rest = {value for value in map(to_decimal, percents) if value != excluded}
    if not rest:
        return None
    nonzero = {value for value in rest if value != ZERO}
    if not nonzero:
        return ZERO
    return nonzero.pop() if len(nonzero) == 1 else None


def line_tax_total(lines: Iterable[PricedLine]) -> Decimal:
    """Sum of every line's tax amount."""
    return sum((line.tax_amount for line in lines), ZERO)


TotalsSource = Literal["printed_tax", "untaxed", "line_tax", "rate"]


@dataclass(frozen=True, slots=True)
class TotalsCheck:
    """Outcome of :func:`reconcile_totals`."""

    matched: bool
    source: TotalsSource | None
    difference: Decimal
    estimated_tax: Decimal | None = None


def reconcile_totals(
    basis: DecimalInput,
    payable: DecimalInput,
    *,
    printed_tax: DecimalInput | None = None,
    line_tax: DecimalInput | None = None,
    tax_rate: DecimalInput | None = None,
    adjustment: DecimalInput = ZERO,
    allow_untaxed: bool = True,
    places: int = 0,
) -> TotalsCheck:
    """Check that ``basis`` (pre-tax lines) plus tax plus ``adjustment`` makes ``payable``.

    Amounts are compared after rounding to ``places`` (whole units by default). A printed tax is
    authoritative when given. Otherwise the explanations are tried in order: no tax (when
    ``allow_untaxed``), the per-line tax sum, then a document-wide ``tax_rate`` whose result is
    reported as ``estimated_tax``. ``adjustment`` carries charges (positive) and deductions
    (negative). ``difference`` is ``payable`` minus the closest explanation tried.
    """
    base = to_decimal(basis, name="basis")
    target = quantize(to_decimal(payable, name="payable"), places)
    extra = to_decimal(adjustment, name="adjustment")

    def gap(tax: Decimal) -> Decimal:
        return target - quantize(base + tax + extra, places)

    if printed_tax is not None:
        diff = gap(to_decimal(printed_tax, name="printed_tax"))
        return TotalsCheck(diff == ZERO, "printed_tax" if diff == ZERO else None, diff)

    attempts: list[tuple[TotalsSource, Decimal, Decimal | None]] = []
    if allow_untaxed:
        attempts.append(("untaxed", ZERO, None))
    if line_tax is not None:
        attempts.append(("line_tax", to_decimal(line_tax, name="line_tax"), None))
    if tax_rate is not None:
        estimated = base * check_percent(tax_rate, name="tax_rate") / HUNDRED
        attempts.append(("rate", estimated, estimated))
    if not attempts:
        return TotalsCheck(False, None, gap(ZERO))

    closest = attempts[0][1]
    for source, tax, estimated_tax in attempts:
        diff = gap(tax)
        if diff == ZERO:
            return TotalsCheck(True, source, diff, estimated_tax)
        if abs(diff) < abs(gap(closest)):
            closest = tax
    return TotalsCheck(False, None, gap(closest))
