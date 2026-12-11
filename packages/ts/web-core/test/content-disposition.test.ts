import { describe, expect, it } from "vitest";

import { filenameFromContentDisposition, sanitizeFilename } from "../src/index.js";

describe("filenameFromContentDisposition", () => {
  it.each([
    ['attachment; filename="report.csv"', "report.csv"],
    ["attachment; filename=report.csv", "report.csv"],
    ['attachment; filename="a \\"quoted\\" name.txt"', 'a "quoted" name.txt'],
    ['attachment; filename="semi;colon.txt"', "semi;colon.txt"],
    ["attachment; filename*=UTF-8''na%C3%AFve%20file.txt", "naïve file.txt"],
    ["attachment; filename*=utf-8'en'caf%C3%A9.txt", "café.txt"],
    ["attachment; filename*=ISO-8859-1''caf%E9.txt", "café.txt"],
    ['attachment; filename="plain.txt"; filename*=UTF-8\'\'%E2%82%AC.txt', "€.txt"],
    ['attachment; FILENAME="UPPER.TXT"', "UPPER.TXT"],
  ])("parses %j", (header, expected) => {
    expect(filenameFromContentDisposition(header)).toBe(expected);
  });

  it.each([
    ['attachment; filename="../../etc/passwd"', "passwd"],
    ['attachment; filename="C:\\\\Windows\\\\evil.exe"', "evil.exe"],
    ["attachment; filename*=UTF-8''..%2F..%2Fsecret.txt", "secret.txt"],
    ['attachment; filename="bad\u0007name\u0000.txt"', "badname.txt"],
    ['attachment; filename="invoice\u202Etxt.exe"', "invoicetxt.exe"],
    ['attachment; filename=".hidden"', "hidden"],
  ])("strips unsafe parts from %j", (header, expected) => {
    expect(filenameFromContentDisposition(header)).toBe(expected);
  });

  it("falls back to filename when filename* is malformed or uses an unsupported charset", () => {
    expect(filenameFromContentDisposition("attachment; filename*=UTF-8''%E0%A4%A; filename=ok.txt")).toBe("ok.txt");
    expect(filenameFromContentDisposition("attachment; filename*=KOI8-R''x.txt; filename=ok.txt")).toBe("ok.txt");
    expect(filenameFromContentDisposition("attachment; filename*=nonsense; filename=ok.txt")).toBe("ok.txt");
  });

  it.each([null, undefined, "", "inline", 'attachment; filename=""', 'attachment; filename="../"', "attachment; filename"])(
    "returns null for %j",
    (header) => {
      expect(filenameFromContentDisposition(header)).toBeNull();
    },
  );

  it("caps the length", () => {
    const name = `${"a".repeat(400)}.txt`;
    expect(filenameFromContentDisposition(`attachment; filename="${name}"`)).toHaveLength(255);
  });
});

describe("sanitizeFilename", () => {
  it("returns null when nothing safe remains", () => {
    expect(sanitizeFilename("...")).toBeNull();
    expect(sanitizeFilename("a/b/")).toBeNull();
  });
});
