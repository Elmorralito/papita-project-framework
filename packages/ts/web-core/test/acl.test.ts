import { describe, expect, it } from "vitest";

import { createAcl } from "../src/index.js";

describe("createAcl", () => {
  it("write implies read by default", () => {
    const acl = createAcl(["orders.write"]);
    expect(acl.can("orders.write")).toBe(true);
    expect(acl.can("orders.read")).toBe(true);
    expect(acl.can("orders.delete")).toBe(false);
    expect(acl.can("users.read")).toBe(false);
  });

  it("read does not imply write", () => {
    const acl = createAcl(["orders.read"]);
    expect(acl.can("orders.write")).toBe(false);
  });

  it("applies custom implications transitively without looping", () => {
    const acl = createAcl(["reports.manage"], {
      implies: { manage: ["write"], write: ["read"], read: ["manage"] },
    });
    expect([...acl.grants].sort()).toEqual(["reports.manage", "reports.read", "reports.write"]);
  });

  it("custom implications replace the default", () => {
    expect(createAcl(["orders.write"], { implies: {} }).can("orders.read")).toBe(false);
  });

  it("supports global and per-resource wildcards", () => {
    expect(createAcl(["*"]).can("anything.at.all")).toBe(true);
    const acl = createAcl(["orders.*"]);
    expect(acl.can("orders.delete")).toBe(true);
    expect(acl.can("invoices.read")).toBe(false);
    expect(acl.grants.has("orders.*")).toBe(true);
    expect(acl.grants.size).toBe(1);
  });

  it("handles dotted resource names", () => {
    const acl = createAcl(["admin.users.write"]);
    expect(acl.can("admin.users.read")).toBe(true);
    expect(acl.can("admin.read")).toBe(false);
  });

  it("ignores empty, non-string and malformed grants", () => {
    const acl = createAcl(["", "  ", 42 as unknown as string, "nodot", ".x", "x.", " orders.read "]);
    expect([...acl.grants].sort()).toEqual([".x", "nodot", "orders.read", "x."]);
    expect(acl.can("orders.read")).toBe(true);
    expect(acl.can("nodot")).toBe(true);
  });

  it("denies blank or non-string permission checks", () => {
    const acl = createAcl(["*"]);
    expect(acl.can("")).toBe(false);
    expect(acl.can(" ")).toBe(false);
    expect(acl.can(undefined as unknown as string)).toBe(false);
  });

  it("accepts null/undefined grants and offers canAny/canAll", () => {
    expect(createAcl(null).can("x.read")).toBe(false);
    expect(createAcl(undefined).grants.size).toBe(0);
    const acl = createAcl(["a.write", "b.read"]);
    expect(acl.canAny(["c.read", "b.read"])).toBe(true);
    expect(acl.canAny(["c.read"])).toBe(false);
    expect(acl.canAll(["a.read", "b.read"])).toBe(true);
    expect(acl.canAll(["a.read", "b.write"])).toBe(false);
    expect(acl.canAll([])).toBe(true);
    expect(acl.canAny([])).toBe(false);
  });

  it("exposes grants as a copy that cannot change later checks", () => {
    const acl = createAcl(["a.read"]);
    const leaked = acl.grants as Set<string>;
    leaked.add("*");
    leaked.add("admin.write");
    leaked.delete("a.read");
    expect(acl.can("admin.write")).toBe(false);
    expect(acl.can("anything.read")).toBe(false);
    expect(acl.can("a.read")).toBe(true);
    expect([...acl.grants]).toEqual(["a.read"]);
  });

  it("is frozen and documented as display-only", async () => {
    const acl = createAcl(["a.read"]);
    expect(Object.isFrozen(acl)).toBe(true);
    const { readFile } = await import("node:fs/promises");
    const source = await readFile(new URL("../src/acl.ts", import.meta.url), "utf8");
    expect(source).toMatch(/Display-only/);
    expect(source).toMatch(/server is authoritative/i);
  });
});
