export type CsvValue = string | number | bigint | boolean | Date | null | undefined;

export type CsvDelimiter = "," | ";" | "\t";

export type CsvColumn<T> =
  | { header: string; key: keyof T & string; value?: never }
  | { header: string; value: (row: T) => CsvValue; key?: never };

export interface ToCsvOptions {
  delimiter?: CsvDelimiter;
  /** Line terminator. RFC 4180 uses CRLF (the default). */
  newline?: "\r\n" | "\n";
  /** Emit the header row. Defaults to `true`. */
  header?: boolean;
  /** Prepend a UTF-8 byte order mark so spreadsheet apps detect the encoding. */
  bom?: boolean;
}

const FORMULA_TRIGGERS = new Set(["=", "+", "-", "@", "\t", "\r"]);

function cellText(value: CsvValue): { text: string; numeric: boolean } {
  if (value === null || value === undefined) return { text: "", numeric: false };
  if (typeof value === "number") return { text: Number.isFinite(value) ? String(value) : "", numeric: true };
  if (typeof value === "bigint") return { text: value.toString(), numeric: true };
  if (typeof value === "boolean") return { text: value ? "true" : "false", numeric: false };
  if (value instanceof Date) {
    return { text: Number.isNaN(value.getTime()) ? "" : value.toISOString(), numeric: false };
  }
  return { text: String(value), numeric: false };
}

/**
 * Encode one CSV cell safely.
 *
 * Text starting with `=`, `+`, `-`, `@`, TAB or CR is prefixed with `'` so spreadsheet apps
 * treat it as text instead of a formula (CSV/formula injection). Real numbers are left alone:
 * they cannot carry a formula, and `-5` must stay numeric. The result is then quoted per
 * RFC 4180 when it contains the delimiter, a quote, CR or LF.
 */
export function safeCsvCell(value: CsvValue, delimiter: CsvDelimiter = ","): string {
  const { text: raw, numeric } = cellText(value);
  const text = !numeric && raw !== "" && FORMULA_TRIGGERS.has(raw[0]!) ? `'${raw}` : raw;
  if (text.includes('"') || text.includes(delimiter) || text.includes("\r") || text.includes("\n")) {
    return `"${text.replaceAll('"', '""')}"`;
  }
  return text;
}

/**
 * Serialize rows to CSV through {@link safeCsvCell}; headers are neutralized as well.
 *
 * @example
 * toCsv(rows, [{ header: "Name", key: "name" }, { header: "Total", value: (r) => r.qty * r.price }]);
 */
export function toCsv<T>(rows: readonly T[], columns: readonly CsvColumn<T>[], options: ToCsvOptions = {}): string {
  const delimiter = options.delimiter ?? ",";
  const newline = options.newline ?? "\r\n";
  const lines: string[] = [];
  if (options.header ?? true) {
    lines.push(columns.map((c) => safeCsvCell(c.header, delimiter)).join(delimiter));
  }
  for (const row of rows) {
    lines.push(
      columns
        .map((column) => {
          const value =
            column.value !== undefined ? column.value(row) : (row[column.key as keyof T] as CsvValue);
          return safeCsvCell(value, delimiter);
        })
        .join(delimiter),
    );
  }
  return (options.bom ? "\uFEFF" : "") + lines.join(newline);
}
