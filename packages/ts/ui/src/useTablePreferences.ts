import { useCallback, useEffect, useMemo, useState } from "react";

import { useIsomorphicLayoutEffect } from "./internal.js";

export interface TablePreferences {
  /** Every known column id, in display order. */
  readonly columnOrder: readonly string[];
  readonly hiddenColumns: readonly string[];
  readonly pageSize: number;
}

export interface TablePreferencesDefaults {
  /** Known column ids in their default order. Stored ids not listed here are discarded. */
  columns: readonly string[];
  hiddenColumns?: readonly string[] | undefined;
  pageSize: number;
  /** Allowed page sizes; a stored size outside this list falls back to `pageSize`. */
  pageSizeOptions?: readonly number[] | undefined;
  /** Columns that can never be hidden (e.g. the row's name). */
  requiredColumns?: readonly string[] | undefined;
}

export interface UseTablePreferencesResult {
  preferences: TablePreferences;
  /** `columnOrder` without hidden columns. */
  visibleColumns: readonly string[];
  /** False until stored preferences have been read (always false during server rendering). */
  hydrated: boolean;
  isColumnVisible: (columnId: string) => boolean;
  /** True for columns listed in `defaults.requiredColumns`, which can never be hidden. */
  isColumnRequired: (columnId: string) => boolean;
  /** Ignored for unknown or required columns, and when it would hide the last visible column. */
  setColumnVisible: (columnId: string, visible: boolean) => void;
  toggleColumn: (columnId: string) => void;
  /** Move a column by `offset` positions (`-1` earlier, `1` later), clamped to the ends. */
  moveColumn: (columnId: string, offset: number) => void;
  setColumnOrder: (order: readonly string[]) => void;
  setPageSize: (pageSize: number) => void;
  /** Restore defaults and remove the stored entry. */
  reset: () => void;
}

const STORAGE_VERSION = 1;
const MAX_STORED_LENGTH = 64 * 1024;
const MAX_PAGE_SIZE = 1000;

interface NormalizedDefaults {
  columns: readonly string[];
  known: ReadonlySet<string>;
  required: ReadonlySet<string>;
  pageSizeOptions: readonly number[] | null;
  preferences: TablePreferences;
}

function uniqueStrings(values: unknown, allowed?: ReadonlySet<string>): string[] | null {
  if (!Array.isArray(values)) return null;
  const out: string[] = [];
  const seen = new Set<string>();
  for (const value of values) {
    if (typeof value !== "string" || seen.has(value)) continue;
    if (allowed !== undefined && !allowed.has(value)) continue;
    seen.add(value);
    out.push(value);
  }
  return out;
}

function isPageSize(value: unknown, options: readonly number[] | null): value is number {
  if (typeof value !== "number" || !Number.isInteger(value) || value < 1 || value > MAX_PAGE_SIZE) return false;
  return options === null || options.includes(value);
}

function normalizeDefaults(defaults: TablePreferencesDefaults): NormalizedDefaults {
  const columns = uniqueStrings(defaults.columns) ?? [];
  if (columns.length === 0) throw new TypeError("useTablePreferences: defaults.columns must list at least one column id.");
  const known = new Set(columns);
  const required = new Set(uniqueStrings(defaults.requiredColumns ?? [], known));
  const options =
    defaults.pageSizeOptions === undefined ? null : defaults.pageSizeOptions.filter((n) => isPageSize(n, null));
  if (!isPageSize(defaults.pageSize, options)) {
    throw new RangeError("useTablePreferences: defaults.pageSize must be an allowed integer page size.");
  }
  let hidden = (uniqueStrings(defaults.hiddenColumns ?? [], known) ?? []).filter((id) => !required.has(id));
  if (hidden.length >= columns.length) hidden = [];
  return {
    columns,
    known,
    required,
    pageSizeOptions: options,
    preferences: Object.freeze({
      columnOrder: Object.freeze(columns),
      hiddenColumns: Object.freeze(hidden),
      pageSize: defaults.pageSize,
    }),
  };
}

/** Validate a candidate field by field; anything invalid falls back to the default value. */
function normalize(candidate: Partial<Record<keyof TablePreferences, unknown>>, d: NormalizedDefaults): TablePreferences {
  const stored = uniqueStrings(candidate.columnOrder, d.known);
  const columnOrder =
    stored === null ? [...d.columns] : [...stored, ...d.columns.filter((id) => !stored.includes(id))];

  let hiddenColumns = uniqueStrings(candidate.hiddenColumns, d.known)?.filter((id) => !d.required.has(id));
  if (hiddenColumns === undefined || hiddenColumns.length >= columnOrder.length) {
    hiddenColumns = [...d.preferences.hiddenColumns];
  }

  const pageSize = isPageSize(candidate.pageSize, d.pageSizeOptions) ? candidate.pageSize : d.preferences.pageSize;
  return Object.freeze({
    columnOrder: Object.freeze(columnOrder),
    hiddenColumns: Object.freeze(hiddenColumns),
    pageSize,
  });
}

/**
 * Parse a stored preferences string. Corrupt, oversized, foreign-version or wrongly typed data
 * never throws: invalid fields fall back to their defaults.
 */
export function parseTablePreferences(raw: string | null, defaults: TablePreferencesDefaults): TablePreferences {
  return parseWith(raw, normalizeDefaults(defaults));
}

function parseWith(raw: string | null, d: NormalizedDefaults): TablePreferences {
  if (raw === null || raw === "" || raw.length > MAX_STORED_LENGTH) return d.preferences;
  let parsed: unknown;
  try {
    parsed = JSON.parse(raw);
  } catch {
    return d.preferences;
  }
  if (parsed === null || typeof parsed !== "object" || Array.isArray(parsed)) return d.preferences;
  const record = parsed as Record<string, unknown>;
  if (record["v"] !== STORAGE_VERSION) return d.preferences;
  return normalize(record, d);
}

function storage(): Storage | null {
  try {
    return typeof window === "undefined" ? null : window.localStorage;
  } catch {
    return null;
  }
}

function readStored(key: string): string | null {
  try {
    return storage()?.getItem(key) ?? null;
  } catch {
    return null;
  }
}

function writeStored(key: string, prefs: TablePreferences): void {
  try {
    storage()?.setItem(key, JSON.stringify({ v: STORAGE_VERSION, ...prefs }));
  } catch {
    /* quota exceeded or storage disabled: keep the in-memory state */
  }
}

function removeStored(key: string): void {
  try {
    storage()?.removeItem(key);
  } catch {
    /* storage disabled */
  }
}

interface State {
  key: string;
  prefs: TablePreferences;
  source: "default" | "stored" | "user";
}

/**
 * Column visibility, column order and page size for one table, persisted in `localStorage`
 * under `storageKey` (include the user id when several people share a browser profile).
 * Stored data is validated against `defaults`; unknown columns are dropped, new ones appended,
 * and storage failures fall back to in-memory state. Changes sync across tabs.
 */
export function useTablePreferences(
  storageKey: string,
  defaults: TablePreferencesDefaults,
): UseTablePreferencesResult {
  const signature = JSON.stringify([
    defaults.columns,
    defaults.hiddenColumns ?? null,
    defaults.pageSize,
    defaults.pageSizeOptions ?? null,
    defaults.requiredColumns ?? null,
  ]);
  // Keyed by value so an inline `defaults` object does not re-read storage on every render.
  const d = useMemo(() => normalizeDefaults(defaults), [signature]);
  const [state, setState] = useState<State>(() => ({ key: storageKey, prefs: d.preferences, source: "default" }));
  const [hydrated, setHydrated] = useState(false);

  useIsomorphicLayoutEffect(() => {
    setState({ key: storageKey, prefs: parseWith(readStored(storageKey), d), source: "stored" });
    setHydrated(true);
  }, [storageKey, d]);

  useEffect(() => {
    if (state.source === "user" && state.key === storageKey) writeStored(storageKey, state.prefs);
  }, [state, storageKey]);

  useEffect(() => {
    if (typeof window === "undefined") return;
    const onStorage = (event: StorageEvent): void => {
      if (event.key !== storageKey && event.key !== null) return;
      setState({ key: storageKey, prefs: parseWith(event.newValue, d), source: "stored" });
    };
    window.addEventListener("storage", onStorage);
    return () => window.removeEventListener("storage", onStorage);
  }, [storageKey, d]);

  const prefs = state.key === storageKey ? state.prefs : d.preferences;

  const update = useCallback(
    (change: (current: TablePreferences) => Partial<Record<keyof TablePreferences, unknown>> | null) => {
      setState((current) => {
        const base = current.key === storageKey ? current.prefs : d.preferences;
        const patch = change(base);
        if (patch === null) return current;
        return { key: storageKey, prefs: normalize({ ...base, ...patch }, d), source: "user" };
      });
    },
    [storageKey, d],
  );

  const setVisibility = useCallback(
    (columnId: string, visible: boolean | "toggle") =>
      update((current) => {
        if (!d.known.has(columnId) || d.required.has(columnId)) return null;
        const isHidden = current.hiddenColumns.includes(columnId);
        const show = visible === "toggle" ? isHidden : visible;
        if (show === !isHidden) return null;
        if (show) return { hiddenColumns: current.hiddenColumns.filter((id) => id !== columnId) };
        if (current.hiddenColumns.length + 1 >= current.columnOrder.length) return null;
        return { hiddenColumns: [...current.hiddenColumns, columnId] };
      }),
    [update, d],
  );

  const reset = useCallback(() => {
    removeStored(storageKey);
    setState({ key: storageKey, prefs: d.preferences, source: "default" });
  }, [storageKey, d]);

  return useMemo(() => {
    const hiddenSet = new Set(prefs.hiddenColumns);
    return {
      preferences: prefs,
      visibleColumns: prefs.columnOrder.filter((id) => !hiddenSet.has(id)),
      hydrated,
      isColumnVisible: (columnId: string) => d.known.has(columnId) && !hiddenSet.has(columnId),
      isColumnRequired: (columnId: string) => d.required.has(columnId),
      setColumnVisible: (columnId: string, visible: boolean) => setVisibility(columnId, visible),
      toggleColumn: (columnId: string) => setVisibility(columnId, "toggle"),
      moveColumn: (columnId: string, offset: number) =>
        update((current) => {
          const from = current.columnOrder.indexOf(columnId);
          if (from < 0 || !Number.isFinite(offset)) return null;
          const to = Math.min(current.columnOrder.length - 1, Math.max(0, from + Math.trunc(offset)));
          if (to === from) return null;
          const order = [...current.columnOrder];
          order.splice(from, 1);
          order.splice(to, 0, columnId);
          return { columnOrder: order };
        }),
      setColumnOrder: (order: readonly string[]) => update(() => ({ columnOrder: order })),
      setPageSize: (pageSize: number) =>
        update(() => (isPageSize(pageSize, d.pageSizeOptions) ? { pageSize } : null)),
      reset,
    };
  }, [prefs, hydrated, d, setVisibility, update, reset]);
}
