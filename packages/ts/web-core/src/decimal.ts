/**
 * Exact decimal arithmetic for money in the browser. Values travel as canonical decimal strings
 * (`"-1234.5"`) and are computed with `BigInt`, so totals match the backend's `Decimal` results
 * (`papita.core.money`) instead of drifting with binary floating point. Rounding is half-up,
 * away from zero, like Python's `ROUND_HALF_UP`.
 */

export interface NumberFormat {
  decimalSeparator: "." | ",";
  /** Thousands separator; omit to reject grouped input. A space also accepts no-break spaces. */
  groupSeparator?: string | undefined;
}

export interface ParseDecimalOptions {
  allowNegative?: boolean | undefined;
  /** Default 12. */
  maxFractionDigits?: number | undefined;
}

export interface LineAmountsInput {
  quantity: string;
  /** Gross (pre-discount) unit price. */
  unitPrice: string;
  discountPercent?: string | undefined;
  taxPercent?: string | undefined;
  /** Money places, default 2. */
  places?: number | undefined;
  /** Net unit price places, default 6. */
  unitPlaces?: number | undefined;
}

export interface LineAmounts {
  netUnitPrice: string;
  grossSubtotal: string;
  netSubtotal: string;
  discountAmount: string;
  taxAmount: string;
  total: string;
}

interface Dec {
  readonly units: bigint;
  readonly scale: number;
}

const MAX_INPUT_LENGTH = 64;
const MAX_PLACES = 12;
const CANONICAL = /^-?\d{1,40}(?:\.\d{1,40})?$/;
const SPACES = new Set([" ", "\u00a0", "\u202f"]);
const SEPARATORS = new Set([".", ",", "'", "\u2019", ...SPACES]);
const HUNDRED: Dec = { units: 100n, scale: 0 };

function checkPlaces(places: number, name: string): number {
  if (!Number.isInteger(places) || places < 0 || places > MAX_PLACES) {
    throw new RangeError(`${name} must be an integer between 0 and ${MAX_PLACES}.`);
  }
  return places;
}

function fromString(value: string): Dec | null {
  if (typeof value !== "string" || !CANONICAL.test(value)) return null;
  const negative = value.startsWith("-");
  const [whole = "0", fraction = ""] = (negative ? value.slice(1) : value).split(".");
  const units = BigInt(whole + fraction);
  return { units: negative ? -units : units, scale: fraction.length };
}

function toString({ units, scale }: Dec): string {
  const negative = units < 0n;
  const digits = (negative ? -units : units).toString().padStart(scale + 1, "0");
  const body = scale === 0 ? digits : `${digits.slice(0, -scale)}.${digits.slice(-scale)}`;
  return negative && units !== 0n ? `-${body}` : body;
}

function align(a: Dec, b: Dec): [bigint, bigint, number] {
  const scale = Math.max(a.scale, b.scale);
  return [a.units * 10n ** BigInt(scale - a.scale), b.units * 10n ** BigInt(scale - b.scale), scale];
}

function add(a: Dec, b: Dec): Dec {
  const [x, y, scale] = align(a, b);
  return { units: x + y, scale };
}

function sub(a: Dec, b: Dec): Dec {
  const [x, y, scale] = align(a, b);
  return { units: x - y, scale };
}

function mul(a: Dec, b: Dec): Dec {
  return { units: a.units * b.units, scale: a.scale + b.scale };
}

function percentOf(value: Dec, percent: Dec): Dec {
  const product = mul(value, percent);
  return { units: product.units, scale: product.scale + 2 };
}

function round(value: Dec, places: number): Dec {
  if (value.scale <= places) return { units: value.units * 10n ** BigInt(places - value.scale), scale: places };
  const divisor = 10n ** BigInt(value.scale - places);
  const magnitude = value.units < 0n ? -value.units : value.units;
  let quotient = magnitude / divisor;
  if ((magnitude % divisor) * 2n >= divisor) quotient += 1n;
  return { units: value.units < 0n ? -quotient : quotient, scale: places };
}

function compare(a: Dec, b: Dec): -1 | 0 | 1 {
  const [x, y] = align(a, b);
  return x === y ? 0 : x < y ? -1 : 1;
}

function isPercent(value: Dec): boolean {
  return value.units >= 0n && compare(value, HUNDRED) <= 0;
}

/**
 * The separators `locale` uses, from `Intl.NumberFormat`. Locales whose decimal mark is neither
 * `.` nor `,` fall back to `.` without grouping.
 */
export function numberFormatForLocale(locale: string): NumberFormat {
  const parts = new Intl.NumberFormat(locale).formatToParts(1234567.5);
  const decimal = parts.find((part) => part.type === "decimal")?.value;
  const group = parts.find((part) => part.type === "group")?.value;
  if (decimal !== "." && decimal !== ",") return { decimalSeparator: "." };
  return group !== undefined && SEPARATORS.has(group) && group !== decimal
    ? { decimalSeparator: decimal, groupSeparator: group }
    : { decimalSeparator: decimal };
}

/**
 * Read typed input under an explicit format and return a canonical decimal string, or `null`.
 * The separators are never guessed: `"1.500"` is 1.5 with `.` as the decimal mark and 1500 with
 * `,` as the decimal mark and `.` grouping. Groups must be well formed; exponents, currency symbols
 * and stray characters are rejected.
 */
export function parseDecimal(raw: string, format: NumberFormat, options: ParseDecimalOptions = {}): string | null {
  const { decimalSeparator, groupSeparator } = format;
  if (decimalSeparator !== "." && decimalSeparator !== ",") throw new TypeError("decimalSeparator must be '.' or ','.");
  if (groupSeparator !== undefined && (!SEPARATORS.has(groupSeparator) || groupSeparator === decimalSeparator)) {
    throw new TypeError("groupSeparator must be a supported separator different from decimalSeparator.");
  }
  const maxFraction = checkPlaces(options.maxFractionDigits ?? MAX_PLACES, "maxFractionDigits");
  if (typeof raw !== "string") return null;
  let text = raw.trim();
  if (text === "" || text.length > MAX_INPUT_LENGTH) return null;
  const negative = text.startsWith("-");
  if (negative) {
    if (options.allowNegative !== true) return null;
    text = text.slice(1);
  }
  const at = text.indexOf(decimalSeparator);
  let whole = at < 0 ? text : text.slice(0, at);
  const fraction = at < 0 ? "" : text.slice(at + 1);
  if (at >= 0 && !/^[0-9]+$/.test(fraction)) return null;
  if (fraction.length > maxFraction) return null;
  if (groupSeparator !== undefined) {
    if (SPACES.has(groupSeparator)) whole = whole.replace(/[ \u00a0\u202f]/g, groupSeparator);
    if (whole.includes(groupSeparator)) {
      const groups = whole.split(groupSeparator);
      const head = groups[0] ?? "";
      if (head.length < 1 || head.length > 3 || groups.slice(1).some((group) => group.length !== 3)) return null;
      whole = groups.join("");
    }
  }
  if (!/^[0-9]+$/.test(whole)) return null;
  const normalized = whole.replace(/^0+(?=\d)/, "");
  const body = fraction === "" ? normalized : `${normalized}.${fraction}`;
  return negative && /[1-9]/.test(body) ? `-${body}` : body;
}

/** Read `19`, `19%` or `0,00 %` as a canonical percent string in [0, 100], or `null`. */
export function parsePercent(raw: string, format: NumberFormat): string | null {
  if (typeof raw !== "string") return null;
  const value = parseDecimal(raw.trim().replace(/\s*%$/, ""), { decimalSeparator: format.decimalSeparator }, {
    maxFractionDigits: 4,
  });
  if (value === null) return null;
  const parsed = fromString(value);
  return parsed !== null && isPercent(parsed) ? value : null;
}

/** Round a canonical decimal string half-up to `places`; `null` when it is not canonical. */
export function roundDecimal(value: string, places: number): string | null {
  const parsed = fromString(value);
  return parsed === null ? null : toString(round(parsed, checkPlaces(places, "places")));
}

/** Compare two canonical decimal strings; `null` when either is not canonical. */
export function compareDecimals(a: string, b: string): -1 | 0 | 1 | null {
  const x = fromString(a);
  const y = fromString(b);
  return x === null || y === null ? null : compare(x, y);
}

/** Exact sum of canonical decimal strings, rounded to `places`; `null` if any value is invalid. */
export function sumDecimals(values: readonly string[], places = 2): string | null {
  let total: Dec = { units: 0n, scale: 0 };
  for (const value of values) {
    const parsed = fromString(value);
    if (parsed === null) return null;
    total = add(total, parsed);
  }
  return toString(round(total, checkPlaces(places, "places")));
}

/**
 * Amounts for one line, computed the same way as `papita.core.money.PricedLine`: the net unit
 * price keeps `unitPlaces`, the subtotals and tax keep `places`, tax is charged on the rounded net
 * subtotal, and `total = netSubtotal + taxAmount`. Returns `null` for negative or non-canonical
 * input and for percents outside [0, 100].
 */
export function computeLineAmounts(input: LineAmountsInput): LineAmounts | null {
  const places = checkPlaces(input.places ?? 2, "places");
  const unitPlaces = checkPlaces(input.unitPlaces ?? 6, "unitPlaces");
  const quantity = fromString(input.quantity);
  const unit = fromString(input.unitPrice);
  const discount = fromString(input.discountPercent ?? "0");
  const tax = fromString(input.taxPercent ?? "0");
  if (quantity === null || unit === null || discount === null || tax === null) return null;
  if (quantity.units < 0n || unit.units < 0n || !isPercent(discount) || !isPercent(tax)) return null;

  const netUnit = round(percentOf(unit, sub(HUNDRED, discount)), unitPlaces);
  const grossSubtotal = round(mul(quantity, unit), places);
  const netSubtotal = round(mul(quantity, netUnit), places);
  const taxAmount = round(percentOf(netSubtotal, tax), places);
  return {
    netUnitPrice: toString(netUnit),
    grossSubtotal: toString(grossSubtotal),
    netSubtotal: toString(netSubtotal),
    discountAmount: toString(sub(grossSubtotal, netSubtotal)),
    taxAmount: toString(taxAmount),
    total: toString(add(netSubtotal, taxAmount)),
  };
}

/** Format a canonical decimal string for display without converting it to a float first. */
export function formatDecimal(value: string, locale: string, options: Intl.NumberFormatOptions = {}): string | null {
  if (fromString(value) === null) return null;
  const format = new Intl.NumberFormat(locale, options) as Intl.NumberFormat & {
    format(value: `${number}`): string;
  };
  return format.format(value as `${number}`);
}
