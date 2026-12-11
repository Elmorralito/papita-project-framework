import { useEffect, useLayoutEffect, type RefObject } from "react";

type ClassValue = string | false | null | undefined;

/** Join truthy class names. */
export function cx(...values: readonly ClassValue[]): string {
  return values.filter((value): value is string => typeof value === "string" && value !== "").join(" ");
}

/** Space-separated id list without blanks or duplicates; `undefined` when empty. */
export function joinIds(...ids: readonly (string | null | undefined | false)[]): string | undefined {
  const seen = new Set<string>();
  for (const value of ids) {
    if (typeof value !== "string") continue;
    for (const id of value.split(/\s+/)) if (id !== "") seen.add(id);
  }
  return seen.size === 0 ? undefined : [...seen].join(" ");
}

/** `useLayoutEffect` in the browser, `useEffect` during server rendering (avoids the SSR warning). */
export const useIsomorphicLayoutEffect = typeof document === "undefined" ? useEffect : useLayoutEffect;

/**
 * Move focus to `ref` when it mounts and whenever `focusKey` changes, and scroll it into view.
 * The target must be focusable (`tabIndex={-1}` for non-interactive elements).
 */
export function useFocusOnChange(ref: RefObject<HTMLElement | null>, focusKey: unknown, enabled = true): void {
  useEffect(() => {
    const node = ref.current;
    if (!enabled || node === null) return;
    node.focus({ preventScroll: true });
    if (typeof node.scrollIntoView === "function") node.scrollIntoView({ block: "nearest" });
  }, [ref, focusKey, enabled]);
}
