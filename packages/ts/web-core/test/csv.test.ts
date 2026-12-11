import { describe, expect, it } from "vitest";

import { safeCsvCell, toCsv, type CsvColumn } from "../src/index.js";

describe("safeCsvCell", () => {
  it.each(["=SUM(A1:A2)", "+1+1", "-2+3", "@cmd", "\tlead", "\rlead"])("neutralises formula trigger %j", (value) => {
    const cell = safeCsvCell(value);
    expect(cell.replace(/^"/, "").startsWith("'")).toBe(true);
  });

  it("prefixes with a quote and keeps the original text", () => {
    expect(safeCsvCell("=1+1")).toBe("'=1+1");
    expect(safeCsvCell("@SUM(1)")).toBe("'@SUM(1)");
  });

  it("quotes neutralised CR-leading cells per RFC 4180", () => {
    expect(safeCsvCell("\r=1")).toBe(`"'\r=1"`);
  });

  it("leaves real numbers numeric, including negatives", () => {
    expect(safeCsvCell(-5)).toBe("-5");
    expect(safeCsvCell(3.25)).toBe("3.25");
    expect(safeCsvCell(-12n)).toBe("-12");
    expect(safeCsvCell(Number.NaN)).toBe("");
    expect(safeCsvCell(Number.POSITIVE_INFINITY)).toBe("");
  });

  it("still neutralises numeric-looking strings", () => {
    expect(safeCsvCell("-5")).toBe("'-5");
  });

  it("renders empty, boolean and date values", () => {
    expect(safeCsvCell(null)).toBe("");
    expect(safeCsvCell(undefined)).toBe("");
    expect(safeCsvCell("")).toBe("");
    expect(safeCsvCell(true)).toBe("true");
    expect(safeCsvCell(false)).toBe("false");
    expect(safeCsvCell(new Date("2026-01-02T03:04:05Z"))).toBe("2026-01-02T03:04:05.000Z");
    expect(safeCsvCell(new Date("invalid"))).toBe("");
  });

  it("quotes delimiters, quotes and line breaks per RFC 4180", () => {
    expect(safeCsvCell("a,b")).toBe('"a,b"');
    expect(safeCsvCell('say "hi"')).toBe('"say ""hi"""');
    expect(safeCsvCell("line1\nline2")).toBe('"line1\nline2"');
    expect(safeCsvCell("plain")).toBe("plain");
  });

  it("quotes for the active delimiter only", () => {
    expect(safeCsvCell("a;b", ";")).toBe('"a;b"');
    expect(safeCsvCell("a,b", ";")).toBe("a,b");
    expect(safeCsvCell("a\tb", "\t")).toBe('"a\tb"');
  });
});

describe("toCsv", () => {
  interface Row {
    name: string;
    qty: number;
    price: number;
  }
  const rows: Row[] = [
    { name: "Widget, large", qty: 2, price: 1.5 },
    { name: "=HYPERLINK(\"http://example.com\")", qty: -1, price: 0 },
  ];
  const columns: CsvColumn<Row>[] = [
    { header: "Name", key: "name" },
    { header: "Qty", key: "qty" },
    { header: "Total", value: (r) => r.qty * r.price },
  ];

  it("serializes rows with CRLF and neutralised, quoted cells", () => {
    expect(toCsv(rows, columns)).toBe(
      ['Name,Qty,Total', '"Widget, large",2,3', `"'=HYPERLINK(""http://example.com"")",-1,0`].join("\r\n"),
    );
  });

  it("neutralises headers too", () => {
    expect(toCsv([], [{ header: "=cmd", value: () => null }])).toBe("'=cmd");
  });

  it("supports delimiter, newline, header and BOM options", () => {
    const out = toCsv(rows.slice(0, 1), columns, { delimiter: ";", newline: "\n", header: false, bom: true });
    expect(out).toBe("\uFEFFWidget, large;2;3");
  });

  it("returns an empty string for no rows and no header", () => {
    expect(toCsv([], columns, { header: false })).toBe("");
  });
});
