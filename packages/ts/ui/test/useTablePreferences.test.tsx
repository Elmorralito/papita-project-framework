import { act, cleanup, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { parseTablePreferences, useTablePreferences, type TablePreferencesDefaults } from "../src/index.js";

const KEY = "papita.table.items";

const defaults: TablePreferencesDefaults = {
  columns: ["name", "status", "owner", "updated"],
  hiddenColumns: ["owner"],
  pageSize: 25,
  pageSizeOptions: [10, 25, 50],
  requiredColumns: ["name"],
};

const DEFAULT_PREFS = { columnOrder: ["name", "status", "owner", "updated"], hiddenColumns: ["owner"], pageSize: 25 };

function stored(value: unknown): void {
  window.localStorage.setItem(KEY, typeof value === "string" ? value : JSON.stringify(value));
}

function readStored(): unknown {
  const raw = window.localStorage.getItem(KEY);
  return raw === null ? null : JSON.parse(raw);
}

function setup(key = KEY, d: TablePreferencesDefaults = defaults) {
  return renderHook(({ k, def }) => useTablePreferences(k, def), { initialProps: { k: key, def: d } });
}

beforeEach(() => window.localStorage.clear());
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("useTablePreferences", () => {
  it("starts from defaults when nothing is stored", () => {
    const { result } = setup();
    expect(result.current.preferences).toEqual(DEFAULT_PREFS);
    expect(result.current.visibleColumns).toEqual(["name", "status", "updated"]);
    expect(result.current.hydrated).toBe(true);
    expect(window.localStorage.getItem(KEY)).toBeNull();
  });

  it("restores valid stored preferences", () => {
    stored({ v: 1, columnOrder: ["updated", "name", "status", "owner"], hiddenColumns: ["status"], pageSize: 50 });
    const { result } = setup();
    expect(result.current.preferences).toEqual({
      columnOrder: ["updated", "name", "status", "owner"],
      hiddenColumns: ["status"],
      pageSize: 50,
    });
    expect(result.current.isColumnVisible("owner")).toBe(true);
    expect(result.current.isColumnVisible("status")).toBe(false);
  });

  it.each([
    ["invalid JSON", "{not json"],
    ["a JSON array", "[1,2,3]"],
    ["a JSON string", '"hello"'],
    ["null", "null"],
    ["a missing version", JSON.stringify({ columnOrder: ["status"], hiddenColumns: [], pageSize: 10 })],
    ["a future version", JSON.stringify({ v: 2, columnOrder: ["status"], hiddenColumns: [], pageSize: 10 })],
    ["an oversized value", JSON.stringify({ v: 1, pad: "x".repeat(70_000) })],
  ])("falls back to defaults for %s", (_label, raw) => {
    stored(raw);
    const { result } = setup();
    expect(result.current.preferences).toEqual(DEFAULT_PREFS);
  });

  it("falls back per field for wrongly typed values", () => {
    stored({ v: 1, columnOrder: "name,status", hiddenColumns: { owner: true }, pageSize: 50 });
    const { result } = setup();
    expect(result.current.preferences).toEqual({ ...DEFAULT_PREFS, pageSize: 50 });
  });

  it.each([7, 0, -10, 25.5, "50", 1e9, null])("rejects page size %j", (pageSize) => {
    stored({ v: 1, columnOrder: DEFAULT_PREFS.columnOrder, hiddenColumns: [], pageSize });
    const { result } = setup();
    expect(result.current.preferences.pageSize).toBe(25);
    expect(result.current.preferences.hiddenColumns).toEqual([]);
  });

  it("drops unknown and duplicate columns, appends new ones and never hides required columns", () => {
    stored({
      v: 1,
      columnOrder: ["status", "legacy", "status", 42, "name"],
      hiddenColumns: ["name", "legacy", "updated", "updated"],
      pageSize: 10,
    });
    const { result } = setup();
    expect(result.current.preferences).toEqual({
      columnOrder: ["status", "name", "owner", "updated"],
      hiddenColumns: ["updated"],
      pageSize: 10,
    });
  });

  it("ignores stored state that would hide every column", () => {
    const d = { columns: ["a", "b"], pageSize: 10 };
    stored({ v: 1, columnOrder: ["a", "b"], hiddenColumns: ["a", "b"], pageSize: 10 });
    const { result } = setup(KEY, d);
    expect(result.current.visibleColumns).toEqual(["a", "b"]);
  });

  it("survives a localStorage that throws on every call", () => {
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
      throw new DOMException("denied", "SecurityError");
    });
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new DOMException("full", "QuotaExceededError");
    });
    vi.spyOn(Storage.prototype, "removeItem").mockImplementation(() => {
      throw new DOMException("denied", "SecurityError");
    });
    const { result } = setup();
    expect(result.current.preferences).toEqual(DEFAULT_PREFS);
    act(() => result.current.setPageSize(50));
    expect(result.current.preferences.pageSize).toBe(50);
    act(() => result.current.reset());
    expect(result.current.preferences).toEqual(DEFAULT_PREFS);
  });

  it("persists visibility, order and page size changes", () => {
    const { result } = setup();
    act(() => result.current.toggleColumn("owner"));
    act(() => result.current.setColumnVisible("status", false));
    act(() => result.current.moveColumn("updated", -10));
    act(() => result.current.setPageSize(10));
    expect(result.current.preferences).toEqual({
      columnOrder: ["updated", "name", "status", "owner"],
      hiddenColumns: ["status"],
      pageSize: 10,
    });
    expect(readStored()).toEqual({ v: 1, ...result.current.preferences });
  });

  it("ignores invalid updates", () => {
    const { result } = setup();
    const before = result.current.preferences;
    act(() => result.current.setColumnVisible("name", false));
    act(() => result.current.setColumnVisible("unknown", false));
    act(() => result.current.setColumnVisible("status", true));
    act(() => result.current.moveColumn("unknown", 1));
    act(() => result.current.moveColumn("updated", 1));
    act(() => result.current.moveColumn("status", Number.NaN));
    act(() => result.current.setPageSize(7));
    expect(result.current.preferences).toBe(before);
    expect(window.localStorage.getItem(KEY)).toBeNull();
  });

  it("refuses to hide the last visible column", () => {
    const { result } = setup(KEY, { columns: ["a", "b"], pageSize: 10 });
    act(() => result.current.setColumnVisible("a", false));
    act(() => result.current.setColumnVisible("b", false));
    expect(result.current.visibleColumns).toEqual(["b"]);
  });

  it("setColumnOrder validates and completes the order", () => {
    const { result } = setup();
    act(() => result.current.setColumnOrder(["owner", "ghost", "name"]));
    expect(result.current.preferences.columnOrder).toEqual(["owner", "name", "status", "updated"]);
  });

  it("reset restores defaults and clears storage", () => {
    const { result } = setup();
    act(() => result.current.setPageSize(50));
    expect(window.localStorage.getItem(KEY)).not.toBeNull();
    act(() => result.current.reset());
    expect(result.current.preferences).toEqual(DEFAULT_PREFS);
    expect(window.localStorage.getItem(KEY)).toBeNull();
  });

  it("syncs from storage events in other tabs", () => {
    const { result } = setup();
    const newValue = JSON.stringify({ v: 1, columnOrder: DEFAULT_PREFS.columnOrder, hiddenColumns: [], pageSize: 50 });
    act(() => {
      window.dispatchEvent(new StorageEvent("storage", { key: "other", newValue: "{}" }));
    });
    expect(result.current.preferences.pageSize).toBe(25);
    act(() => {
      window.dispatchEvent(new StorageEvent("storage", { key: KEY, newValue }));
    });
    expect(result.current.preferences.pageSize).toBe(50);
    act(() => {
      window.dispatchEvent(new StorageEvent("storage", { key: KEY, newValue: "corrupt" }));
    });
    expect(result.current.preferences).toEqual(DEFAULT_PREFS);
  });

  it("switching storage keys loads the new entry without copying the old one", () => {
    window.localStorage.setItem("other", JSON.stringify({ v: 1, pageSize: 10 }));
    const { result, rerender } = setup();
    act(() => result.current.setPageSize(50));
    rerender({ k: "other", def: defaults });
    expect(result.current.preferences.pageSize).toBe(10);
    expect(JSON.parse(window.localStorage.getItem("other")!)).toEqual({ v: 1, pageSize: 10 });
  });

  it("keeps state stable when defaults are passed inline", () => {
    const { result, rerender } = setup();
    act(() => result.current.setPageSize(50));
    rerender({ k: KEY, def: { ...defaults } });
    expect(result.current.preferences.pageSize).toBe(50);
  });

  it("rejects unusable defaults", () => {
    expect(() => parseTablePreferences(null, { columns: [], pageSize: 10 })).toThrow(TypeError);
    expect(() => parseTablePreferences(null, { columns: ["a"], pageSize: 10, pageSizeOptions: [20] })).toThrow(
      RangeError,
    );
  });

  it("parseTablePreferences is usable without React", () => {
    expect(parseTablePreferences(null, defaults)).toEqual(DEFAULT_PREFS);
    expect(Object.isFrozen(parseTablePreferences("{}", defaults))).toBe(true);
  });
});
