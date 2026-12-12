import { describe, expect, it } from "vitest";

import { ApiError, locToPath, mapServerErrors } from "../src/index.js";

const validation = (errors: unknown[]) =>
  new ApiError({ status: 422, errorCode: "VALIDATION_ERROR", message: "The request is invalid.", details: { errors } });

describe("locToPath", () => {
  it.each([
    [["body", "email"], "email"],
    [["query", "page"], "page"],
    [["path", "id"], "id"],
    [["body", "items", 0, "name"], "items.0.name"],
    [["name"], "name"],
    [["body"], null],
    [[], null],
    ["email", null],
    [["body", "__proto__", "x"], null],
    [["body", "constructor"], null],
  ])("%j -> %j", (loc, expected) => {
    expect(locToPath(loc)).toBe(expected);
  });
});

describe("mapServerErrors", () => {
  it("maps envelope validation details from an ApiError", () => {
    const result = mapServerErrors(
      validation([
        { loc: ["body", "email"], msg: "Field required", type: "missing" },
        { loc: ["body", "email"], msg: "Second message", type: "x" },
        { loc: ["query", "page"], msg: "Must be positive" },
      ]),
    );
    expect(result.fields).toEqual({ email: "Field required", page: "Must be positive" });
    expect(result.entries).toEqual([
      { name: "email", message: "Field required", type: "missing" },
      { name: "email", message: "Second message", type: "x" },
      { name: "page", message: "Must be positive" },
    ]);
    expect(result.formErrors).toEqual([]);
  });

  it("accepts the details object, the legacy body and a bare array", () => {
    const items = [{ loc: ["body", "name"], msg: "Too short" }];
    for (const source of [{ errors: items }, { detail: items }, items]) {
      expect(mapServerErrors(source).fields).toEqual({ name: "Too short" });
    }
  });

  it("applies fieldMap and collects unmapped nested paths when nesting is disabled", () => {
    const result = mapServerErrors(
      {
        errors: [
          { loc: ["body", "address", "city"], msg: "Required" },
          { loc: ["body", "address", "zip"], msg: "Invalid" },
          { loc: ["body"], msg: "Body is malformed" },
        ],
      },
      { fieldMap: { "address.city": "city" }, allowNested: false },
    );
    expect(result.fields).toEqual({ city: "Required" });
    expect(result.formErrors).toEqual(["address.zip: Invalid", "Body is malformed"]);
  });

  it("keeps nested dotted names by default", () => {
    expect(mapServerErrors({ errors: [{ loc: ["body", "items", 1, "qty"], msg: "Bad" }] }).fields).toEqual({
      "items.1.qty": "Bad",
    });
  });

  it("ignores items without a usable message and never pollutes prototypes", () => {
    const result = mapServerErrors({
      errors: [null, "x", { loc: ["body", "a"] }, { loc: ["body", "a"], msg: "  " }, { loc: ["body", "__proto__"], msg: "p" }],
    });
    expect(result.entries).toEqual([]);
    expect(result.formErrors).toEqual(["p"]);
    expect(({} as Record<string, unknown>)["p"]).toBeUndefined();
    expect(Object.getPrototypeOf(result.fields)).toBe(Object.prototype);
  });

  it("does not treat fieldMap prototype keys as mappings", () => {
    const result = mapServerErrors({ errors: [{ loc: ["body", "toString"], msg: "m" }] }, { fieldMap: {} });
    expect(result.fields).toEqual({ toString: "m" });
  });

  it("accepts a `message` key as an alternative to `msg`", () => {
    expect(mapServerErrors([{ loc: ["title"], message: "Required" }]).fields).toEqual({ title: "Required" });
  });

  it("returns empty results for unrelated input", () => {
    for (const source of [undefined, null, 42, "x", new Error("e"), { other: [] }]) {
      expect(mapServerErrors(source)).toEqual({ fields: {}, entries: [], formErrors: [] });
    }
  });
});
