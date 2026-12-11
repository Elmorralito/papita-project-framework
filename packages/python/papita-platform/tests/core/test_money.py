from __future__ import annotations

from decimal import ROUND_HALF_EVEN, Decimal

import pytest
from pydantic import BaseModel, ValidationError

from papita.core.errors import BadRequestError
from papita.core.money import (
    InvalidAmountError,
    LineReading,
    Percent,
    PricedLine,
    Tolerance,
    check_percent,
    explain_line_total,
    line_tax_total,
    parse_decimal,
    parse_percent,
    quantize,
    reconcile_totals,
    single_remaining_percent,
    to_decimal,
)

D = Decimal


class TestToDecimal:
    @pytest.mark.parametrize("value", [1.5, True, False])
    def test_rejects_floats_and_bools(self, value: object) -> None:
        with pytest.raises(TypeError):
            to_decimal(value)  # type: ignore[arg-type]

    @pytest.mark.parametrize("value", ["abc", "NaN", "Infinity", "-inf", ""])
    def test_rejects_non_finite_or_garbage(self, value: str) -> None:
        with pytest.raises(InvalidAmountError):
            to_decimal(value)

    def test_accepts_int_str_decimal(self) -> None:
        assert to_decimal(3) == D(3)
        assert to_decimal("2.50") == D("2.50")
        assert to_decimal(D("1.1")) == D("1.1")

    def test_error_is_both_bad_request_and_value_error(self) -> None:
        error = InvalidAmountError()
        assert isinstance(error, BadRequestError)
        assert isinstance(error, ValueError)
        assert error.code == "INVALID_AMOUNT"


class TestParseDecimal:
    @pytest.mark.parametrize(
        ("text", "kwargs", "expected"),
        [
            ("1234.56", {}, "1234.56"),
            (" 7 ", {}, "7"),
            ("1,234.5", {"group_separator": ","}, "1234.5"),
            ("1.234.567,89", {"decimal_separator": ",", "group_separator": "."}, "1234567.89"),
            ("1 234,5", {"decimal_separator": ",", "group_separator": " "}, "1234.5"),
            ("1 234 567,5", {"decimal_separator": ",", "group_separator": "\u202f"}, "1234567.5"),
            ("0,5", {"decimal_separator": ","}, "0.5"),
            ("-12.5", {"allow_negative": True}, "-12.5"),
            ("1500", {"decimal_separator": ",", "group_separator": "."}, "1500"),
        ],
    )
    def test_reads_explicit_formats(self, text: str, kwargs: dict, expected: str) -> None:
        assert parse_decimal(text, **kwargs) == D(expected)

    def test_same_text_differs_by_format(self) -> None:
        assert parse_decimal("1.500") == D("1.5")
        assert parse_decimal("1.500", decimal_separator=",", group_separator=".") == D(1500)

    @pytest.mark.parametrize(
        ("text", "kwargs"),
        [
            ("", {}),
            ("   ", {}),
            ("1,5", {}),
            ("12.34.56", {"decimal_separator": ",", "group_separator": "."}),
            ("1,23", {"group_separator": ","}),
            ("1234,567", {"group_separator": ","}),
            (",123", {"group_separator": ","}),
            ("1e5", {}),
            ("NaN", {}),
            ("$10", {}),
            ("-1", {}),
            ("1.", {}),
            (".5", {}),
            ("١٢٣", {}),
            ("1" * 65, {}),
            ("0.1234567890123", {}),
        ],
    )
    def test_rejects_ambiguous_or_malformed(self, text: str, kwargs: dict) -> None:
        with pytest.raises(InvalidAmountError):
            parse_decimal(text, **kwargs)

    def test_rejects_conflicting_separators(self) -> None:
        with pytest.raises(ValueError, match="group_separator"):
            parse_decimal("1", group_separator=".")
        with pytest.raises(ValueError, match="decimal_separator"):
            parse_decimal("1", decimal_separator=";")  # type: ignore[arg-type]


class TestPercent:
    @pytest.mark.parametrize(
        ("text", "sep", "expected"),
        [
            ("19%", ".", "19"),
            ("0,00 %", ",", "0.00"),
            ("5", ".", "5"),
            ("100%", ".", "100"),
            ("12.5%", ".", "12.5"),
        ],
    )
    def test_parse(self, text: str, sep: str, expected: str) -> None:
        assert parse_percent(text, decimal_separator=sep) == D(expected)  # type: ignore[arg-type]

    @pytest.mark.parametrize("text", ["101%", "-5%", "%", "abc", "19%%"])
    def test_parse_rejects(self, text: str) -> None:
        with pytest.raises(InvalidAmountError):
            parse_percent(text)

    def test_check_percent_bounds(self) -> None:
        assert check_percent(0) == D(0)
        assert check_percent("100") == D(100)
        with pytest.raises(InvalidAmountError):
            check_percent("100.01")

    def test_pydantic_field(self) -> None:
        class Model(BaseModel):
            rate: Percent

        assert Model(rate=D("19.5")).rate == D("19.5")
        for bad in ("101", "-1", "1.234"):
            with pytest.raises(ValidationError):
                Model(rate=D(bad))


class TestTolerance:
    def test_relative_only_below_threshold(self) -> None:
        rule = Tolerance(D("0.01"), D(1), D(100))
        assert rule.allows(D("50.4"), D(50))
        assert not rule.allows(D("50.6"), D(50))

    def test_absolute_floor_above_threshold(self) -> None:
        rule = Tolerance(D("0.01"), D(1), D(100))
        assert rule.allows(D(101), D(100))
        assert rule.allows(D("1010"), D(1000))
        assert not rule.allows(D("1010.01"), D(1000))

    def test_rejects_negative(self) -> None:
        with pytest.raises(ValueError):
            Tolerance(D("-0.1"))


class TestQuantize:
    def test_half_up_by_default(self) -> None:
        assert quantize(D("2.345"), 2) == D("2.35")
        assert quantize(D("-2.345"), 2) == D("-2.35")
        assert quantize(D("2.345"), 2, ROUND_HALF_EVEN) == D("2.34")

    def test_places_bounds(self) -> None:
        with pytest.raises(ValueError):
            quantize(D(1), 13)


class TestPricedLine:
    def test_amounts(self) -> None:
        line = PricedLine(D(3), D("1000"), discount_percent=D(10), tax_percent=D(19))
        assert line.net_unit_price == D("900.000000")
        assert line.gross_subtotal == D("3000.00")
        assert line.net_subtotal == D("2700.00")
        assert line.discount_amount == D("300.00")
        assert line.tax_amount == D("513.00")
        assert line.total == D("3213.00")

    def test_rounding_steps(self) -> None:
        line = PricedLine(D("1.5"), D("0.333333"), discount_percent=D("12.5"), tax_percent=D(5))
        assert line.net_unit_price == D("0.291666")
        assert line.net_subtotal == D("0.44")
        assert line.tax_amount == D("0.02")
        assert line.total == D("0.46")

    def test_correcting_discount_does_not_discount_twice(self) -> None:
        line = PricedLine(D(2), D(100), discount_percent=D(10))
        corrected = line.with_changes(discount_percent=D(20))
        assert corrected.unit_price == D(100)
        assert corrected.net_unit_price == D("80.000000")
        assert corrected.with_changes(discount_percent=D(20)).total == corrected.total

    def test_with_changes_keeps_unspecified(self) -> None:
        line = PricedLine(D(2), D(100), D(5), D(19))
        changed = line.with_changes(quantity=D(4))
        assert (changed.quantity, changed.unit_price, changed.discount_percent, changed.tax_percent) == (
            D(4),
            D(100),
            D(5),
            D(19),
        )
        assert line.with_changes(tax_percent=0).tax_percent == D(0)

    def test_from_net_unit_price(self) -> None:
        line = PricedLine.from_net_unit_price(D(1), D(85), discount_percent=D(15), tax_percent=D(19))
        assert line.unit_price == D("100.000000")
        assert line.net_unit_price == D("85.000000")
        with pytest.raises(InvalidAmountError):
            PricedLine.from_net_unit_price(1, 0, discount_percent=100)

    @pytest.mark.parametrize(
        "kwargs",
        [
            {"quantity": D(-1), "unit_price": D(1)},
            {"quantity": D(1), "unit_price": D(-1)},
            {"quantity": D(1), "unit_price": D(1), "discount_percent": D(101)},
            {"quantity": D(1), "unit_price": D(1), "tax_percent": D(-1)},
        ],
    )
    def test_rejects_out_of_range(self, kwargs: dict) -> None:
        with pytest.raises(InvalidAmountError):
            PricedLine(**kwargs)

    def test_rejects_float_and_bad_places(self) -> None:
        with pytest.raises(TypeError):
            PricedLine(1.0, D(1))  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            PricedLine(D(1), D(1), places=13)

    def test_line_tax_total(self) -> None:
        lines = [PricedLine(D(1), D(100), tax_percent=D(19)), PricedLine(D(2), D(50), tax_percent=D(5))]
        assert line_tax_total(lines) == D("24.00")
        assert line_tax_total([]) == D(0)


class TestExplainLineTotal:
    def test_plain_match_comes_first(self) -> None:
        readings = explain_line_total(D(1000), D(1000), tax_candidates=[D(19)], discount_candidates=[D(5)])
        assert readings[0].kind == "plain"

    def test_tax_only(self) -> None:
        readings = explain_line_total(D(1000), D(1190), tax_candidates=[D(19), D(5)])
        assert [(r.discount_percent, r.tax_percent) for r in readings] == [(None, D(19))]
        assert readings[0].kind == "tax"

    def test_discount_and_tax(self) -> None:
        readings = explain_line_total(
            D(1000), D("1130.50"), discount_candidates=[D(5), D(19)], tax_candidates=[D(19), D(5)]
        )
        assert readings[0] == LineReading(D(5), D(19), D("1130.500"), D("0.000"))
        assert readings[0].kind == "discount_and_tax"

    def test_discount_only(self) -> None:
        readings = explain_line_total(D(1000), D(950), discount_candidates=[D(5)])
        assert readings[0].kind == "discount"

    def test_discount_readings_use_tight_tolerance(self) -> None:
        assert explain_line_total(D(10000), D(9560), discount_candidates=[D(5)]) == []
        loose = Tolerance(D("0.01"))
        assert explain_line_total(D(10000), D(9560), discount_candidates=[D(5)], discount_tolerance=loose)

    def test_ignores_out_of_range_candidates(self) -> None:
        readings = explain_line_total(
            D(100), D(40), discount_candidates=[D(60)], tax_candidates=[D(0), D(150)]
        )
        assert readings == []

    def test_no_match(self) -> None:
        assert explain_line_total(D(100), D(500), tax_candidates=[D(19)]) == []


class TestSingleRemainingPercent:
    @pytest.mark.parametrize(
        ("percents", "exclude", "expected"),
        [
            ([D(5), D(19)], D(5), D(19)),
            ([D(0), D(0)], None, D(0)),
            ([D(5)], D(5), None),
            ([], None, None),
            ([D(5), D(19)], None, None),
            ([D(19), D(19), D(0)], None, D(19)),
        ],
    )
    def test_cases(self, percents: list[Decimal], exclude: Decimal | None, expected: Decimal | None) -> None:
        assert single_remaining_percent(percents, exclude=exclude) == expected


class TestReconcileTotals:
    def test_printed_tax_is_authoritative(self) -> None:
        check = reconcile_totals(D(1000), D(1190), printed_tax=D(190), line_tax=D(0))
        assert (check.matched, check.source, check.difference) == (True, "printed_tax", D(0))
        miss = reconcile_totals(D(1000), D(1200), printed_tax=D(190))
        assert (miss.matched, miss.source, miss.difference) == (False, None, D(10))

    def test_untaxed_then_line_tax_then_rate(self) -> None:
        assert reconcile_totals(D(1000), D("1000.4")).source == "untaxed"
        assert reconcile_totals(D(1000), D(1100), line_tax=D(100)).source == "line_tax"
        check = reconcile_totals(D(1000), D(1190), line_tax=D(50), tax_rate=D(19))
        assert (check.source, check.estimated_tax) == ("rate", D(190))

    def test_allow_untaxed_false_skips_plain(self) -> None:
        check = reconcile_totals(D(1000), D(1000), allow_untaxed=False, line_tax=D(10))
        assert not check.matched
        assert check.difference == D(-10)

    def test_adjustment_and_places(self) -> None:
        assert reconcile_totals(D(1000), D(1140), line_tax=D(190), adjustment=D(-50)).matched
        assert not reconcile_totals(D("10.00"), D("10.01"), places=2).matched
        assert reconcile_totals(D("10.00"), D("10.01")).matched

    def test_reports_closest_difference(self) -> None:
        check = reconcile_totals(D(1000), D(1195), line_tax=D(190))
        assert (check.matched, check.difference) == (False, D(5))

    def test_no_explanations(self) -> None:
        check = reconcile_totals(D(10), D(12), allow_untaxed=False)
        assert (check.matched, check.source, check.difference) == (False, None, D(2))
