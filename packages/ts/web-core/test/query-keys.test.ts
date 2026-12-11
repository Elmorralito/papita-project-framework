import { describe, expect, it } from "vitest";

import { createQueryKeys } from "../src/index.js";

const scope = { tenantId: "tenant-a", principalId: "user-1" };

describe("createQueryKeys", () => {
  it("prefixes every key with tenant and principal", () => {
    const keys = createQueryKeys(scope);
    expect(keys.all).toEqual(["tenant-a", "user-1"]);
    expect(keys.scope).toEqual(scope);
    expect(keys.key("me", "settings")).toEqual(["tenant-a", "user-1", "me", "settings"]);
  });

  it("builds resource all/list/detail keys", () => {
    const items = createQueryKeys(scope).resource("items");
    expect(items.all).toEqual(["tenant-a", "user-1", "items"]);
    expect(items.lists()).toEqual(["tenant-a", "user-1", "items", "list"]);
    expect(items.list()).toEqual(["tenant-a", "user-1", "items", "list", {}]);
    expect(items.details()).toEqual(["tenant-a", "user-1", "items", "detail"]);
    expect(items.detail("abc")).toEqual(["tenant-a", "user-1", "items", "detail", "abc"]);
    expect(items.detail(7)).toEqual(["tenant-a", "user-1", "items", "detail", 7]);
  });

  it("keeps hierarchical prefixes so broad invalidation matches narrow keys", () => {
    const keys = createQueryKeys(scope);
    const items = keys.resource("items");
    const narrow = items.list({ page: 2 });
    for (const prefix of [keys.all, items.all, items.lists()]) {
      expect(narrow.slice(0, prefix.length)).toEqual([...prefix]);
    }
    expect(items.detail(1).slice(0, items.details().length)).toEqual([...items.details()]);
  });

  it("normalizes list params: sorted keys, undefined dropped, null kept", () => {
    const items = createQueryKeys(scope).resource("items");
    const a = items.list({ status: "open", page: 1, q: undefined, tag: null });
    const b = items.list({ tag: null, page: 1, status: "open" });
    expect(JSON.stringify(a)).toBe(JSON.stringify(b));
    expect(Object.keys(a[4])).toEqual(["page", "status", "tag"]);
  });

  it("rejects a __proto__ param key instead of letting key hashers drop it", () => {
    const items = createQueryKeys(scope).resource("items");
    const params = JSON.parse('{"__proto__": "x", "page": 1}') as Record<string, string | number>;
    expect(() => items.list(params)).toThrow(TypeError);
    expect(() => items.list(params)).toThrow(/__proto__/);
    const polluting = JSON.parse('{"__proto__": {"admin": true}}') as Record<string, never>;
    expect(() => items.list(polluting)).toThrow(TypeError);
    expect(() => items.list(JSON.parse('{"__proto__": null}') as Record<string, null>)).toThrow(TypeError);
  });

  it("gives distinct params distinct hashes under a TanStack-style key hasher", () => {
    // Mirrors TanStack Query's hashKey: plain objects are rebuilt with sorted keys.
    const hashKey = (key: readonly unknown[]): string =>
      JSON.stringify(key, (_name, value: unknown) =>
        value !== null && typeof value === "object" && !Array.isArray(value)
          ? Object.keys(value)
              .sort()
              .reduce<Record<string, unknown>>((result, k) => {
                result[k] = (value as Record<string, unknown>)[k];
                return result;
              }, {})
          : value,
      );
    const items = createQueryKeys(scope).resource("items");
    const variants = [
      items.list(),
      items.list({ q: "x" }),
      items.list({ q: "y" }),
      items.list({ q: "x", constructor: "evil" }),
      items.list({ q: "x", prototype: "evil" }),
      items.list({ q: "x", page: 2 }),
    ];
    expect(new Set(variants.map(hashKey)).size).toBe(variants.length);
    expect(hashKey(items.list({ page: 1, q: "x" }))).toBe(hashKey(items.list({ q: "x", page: 1 })));
  });

  it("copies and freezes array params", () => {
    const ids = ["x", "y"];
    const key = createQueryKeys(scope).resource("items").list({ ids });
    ids.push("z");
    expect(key[4]["ids"]).toEqual(["x", "y"]);
    expect(Object.isFrozen(key[4]["ids"])).toBe(true);
  });

  it("isolates tenants and principals", () => {
    const a = createQueryKeys(scope).resource("items").detail(1);
    const b = createQueryKeys({ ...scope, tenantId: "tenant-b" }).resource("items").detail(1);
    const c = createQueryKeys({ ...scope, principalId: "user-2" }).resource("items").detail(1);
    expect(a).not.toEqual(b);
    expect(a).not.toEqual(c);
  });

  it("returns frozen keys", () => {
    const keys = createQueryKeys(scope);
    const items = keys.resource("items");
    for (const value of [keys, keys.all, keys.scope, items, items.all, items.lists(), items.list(), items.detail(1)]) {
      expect(Object.isFrozen(value)).toBe(true);
    }
  });

  it.each([
    [{ tenantId: "", principalId: "u" }],
    [{ tenantId: "t", principalId: " " }],
    [{ tenantId: 1, principalId: "u" }],
    [null],
  ])("rejects invalid scope %j", (bad) => {
    expect(() => createQueryKeys(bad as never)).toThrow(TypeError);
  });

  it("rejects an empty resource name", () => {
    expect(() => createQueryKeys(scope).resource("")).toThrow(TypeError);
  });
});
