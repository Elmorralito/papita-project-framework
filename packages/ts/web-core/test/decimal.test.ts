import { describe, expect, it } from "vitest";

import {
  compareDecimals,
  computeLineAmounts,
  formatDecimal,
  numberFormatForLocale,
  parseDecimal,
  parsePercent,
  roundDecimal,
  sumDecimals,
  type NumberFormat,
} from "../src/index.js";

const DOT: NumberFormat = { decimalSeparator: "." };
const DOT_GROUPED: NumberFormat = { decimalSeparator: ".", groupSeparator: "," };
const COMMA_GROUPED: NumberFormat = { decimalSeparator: ",", groupSeparator: "." };

describe("parseDecimal", () => {
  it.each([
    ["1234.56", DOT, "1234.56"],
    [" 7 ", DOT, "7"],
    ["007.50", DOT, "7.50"],
    ["1,234.5", DOT_GROUPED, "1234.5"],
    ["1.234.567,89", COMMA_GROUPED, "1234567.89"],
    ["1 234,5", { decimalSeparator: ",", groupSeparator: "\u202f" }, "1234.5"],
    ["1\u00a0234,5", { decimalSeparator: ",", groupSeparator: " " }, "1234.5"],
    ["0,5", { decimalSeparator: "," }, "0.5"],
    ["1500", COMMA_GROUPED, "1500"],
  ] as const)("reads %j", (raw, format, expected) => {
    expect(parseDecimal(raw, format)).toBe(expected);
  });

  it("never guesses which separator is which", () => {
    expect(parseDecimal("1.500", DOT)).toBe("1.500");
    expect(parseDecimal("1.500", COMMA_GROUPED)).toBe("1500");
  });

  it.each([
    ["", DOT],
    ["1,5", DOT],
    ["12.34.56", COMMA_GROUPED],
    ["1,23", DOT_GROUPED],
    ["1234,567", DOT_GROUPED],
    [",123", DOT_GROUPED],
    ["1e5", DOT],
    ["NaN", DOT],
    ["Infinity", DOT],
    ["$10", DOT],
    ["-1", DOT],
    ["1.", DOT],
    [".5", DOT],
    ["١٢٣", DOT],
    ["1".repeat(65), DOT],
    ["0.1234567890123", DOT],
  ] as const)("rejects %j", (raw, format) => {
    expect(parseDecimal(raw, format)).toBeNull();
  });

  it("reads negatives only when allowed", () => {
    expect(parseDecimal("-12.5", DOT, { allowNegative: true })).toBe("-12.5");
    expect(parseDecimal("-0", DOT, { allowNegative: true })).toBe("0");
  });

  it("rejects conflicting or unsupported separators", () => {
    expect(() => parseDecimal("1", { decimalSeparator: ".", groupSeparator: "." })).toThrow(TypeError);
    expect(() => parseDecimal("1", { decimalSeparator: ";" as "." })).toThrow(TypeError);
    expect(() => parseDecimal("1", DOT, { maxFractionDigits: 20 })).toThrow(RangeError);
  });
});

describe("parsePercent", () => {
  it.each([
    ["19%", DOT, "19"],
    ["0,00 %", { decimalSeparator: "," } as NumberFormat, "0.00"],
    ["100", DOT, "100"],
    ["12.5%", DOT, "12.5"],
  ] as const)("reads %j", (raw, format, expected) => {
    expect(parsePercent(raw, format)).toBe(expected);
  });

  it.each(["101%", "-5%", "%", "abc", "19%%", "100.01"])("rejects %j", (raw) => {
    expect(parsePercent(raw, DOT)).toBeNull();
  });
});

describe("numberFormatForLocale", () => {
  it("derives separators from Intl", () => {
    expect(numberFormatForLocale("en-US")).toEqual({ decimalSeparator: ".", groupSeparator: "," });
    expect(numberFormatForLocale("de-DE")).toEqual({ decimalSeparator: ",", groupSeparator: "." });
    const french = numberFormatForLocale("fr-FR");
    expect(french.decimalSeparator).toBe(",");
    expect(parseDecimal("1 234,5", french)).toBe("1234.5");
  });
});

describe("rounding and sums", () => {
  it("rounds half up, away from zero", () => {
    expect(roundDecimal("2.345", 2)).toBe("2.35");
    expect(roundDecimal("-2.345", 2)).toBe("-2.35");
    expect(roundDecimal("2.344", 2)).toBe("2.34");
    expect(roundDecimal("2", 2)).toBe("2.00");
    expect(roundDecimal("-0.004", 2)).toBe("0.00");
    expect(roundDecimal("abc", 2)).toBeNull();
    expect(() => roundDecimal("1", 13)).toThrow(RangeError);
  });

  it("sums exactly where floats drift", () => {
    expect(0.1 + 0.2).not.toBe(0.3);
    expect(sumDecimals(["0.1", "0.2"])).toBe("0.30");
    expect(sumDecimals(["10.005", "-0.005"], 3)).toBe("10.000");
    expect(sumDecimals([])).toBe("0.00");
    expect(sumDecimals(["1", "1e3"])).toBeNull();
  });

  it("compares", () => {
    expect(compareDecimals("1.50", "1.5")).toBe(0);
    expect(compareDecimals("-1", "0.1")).toBe(-1);
    expect(compareDecimals("10", "9.99")).toBe(1);
    expect(compareDecimals("x", "1")).toBeNull();
  });
});

describe("computeLineAmounts", () => {
  it("matches the backend PricedLine vectors", () => {
    expect(computeLineAmounts({ quantity: "3", unitPrice: "1000", discountPercent: "10", taxPercent: "19" })).toEqual({
      netUnitPrice: "900.000000",
      grossSubtotal: "3000.00",
      netSubtotal: "2700.00",
      discountAmount: "300.00",
      taxAmount: "513.00",
      total: "3213.00",
    });
    expect(
      computeLineAmounts({ quantity: "1.5", unitPrice: "0.333333", discountPercent: "12.5", taxPercent: "5" }),
    ).toMatchObject({ netUnitPrice: "0.291666", netSubtotal: "0.44", taxAmount: "0.02", total: "0.46" });
  });

  it("defaults percents to zero and honours places", () => {
    expect(computeLineAmounts({ quantity: "2", unitPrice: "1.005", places: 0, unitPlaces: 3 })).toEqual({
      netUnitPrice: "1.005",
      grossSubtotal: "2",
      netSubtotal: "2",
      discountAmount: "0",
      taxAmount: "0",
      total: "2",
    });
  });

  it.each([
    { quantity: "-1", unitPrice: "1" },
    { quantity: "1", unitPrice: "-1" },
    { quantity: "1", unitPrice: "1", discountPercent: "101" },
    { quantity: "1", unitPrice: "1", taxPercent: "-1" },
    { quantity: "1,5", unitPrice: "1" },
    { quantity: "", unitPrice: "1" },
  ])("returns null for %j", (input) => {
    expect(computeLineAmounts(input)).toBeNull();
  });
});

describe("formatDecimal", () => {
  it("formats without float conversion", () => {
    expect(formatDecimal("12345678901234567.89", "en-US", { minimumFractionDigits: 2 })).toBe(
      "12,345,678,901,234,567.89",
    );
    expect(formatDecimal("1234.5", "de-DE", { minimumFractionDigits: 2 })).toBe("1.234,50");
    expect(formatDecimal("1e3", "en-US")).toBeNull();
  });
});
