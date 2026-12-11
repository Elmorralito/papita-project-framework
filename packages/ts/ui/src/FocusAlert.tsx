import { useRef, type ComponentPropsWithRef, type ReactNode } from "react";

import { cx, useFocusOnChange } from "./internal.js";
import type { NoticeTone } from "./StatusNotice.js";

export interface FocusAlertProps extends Omit<ComponentPropsWithRef<"div">, "role" | "tabIndex" | "ref"> {
  tone?: NoticeTone | undefined;
  /** Focus moves to the alert on mount and again whenever this value changes. */
  focusKey?: unknown;
}

/**
 * Assertive alert (`role="alert"`) that takes keyboard focus when it appears, so keyboard and
 * screen-reader users land on the problem (e.g. a failed form submit) instead of losing context.
 */
export function FocusAlert({ tone = "block", focusKey, className, children, ...rest }: FocusAlertProps): ReactNode {
  const ref = useRef<HTMLDivElement>(null);
  useFocusOnChange(ref, focusKey);
  return (
    <div
      {...rest}
      ref={ref}
      role="alert"
      tabIndex={-1}
      className={cx("papita-focus-alert", `papita-notice`, `papita-notice--${tone}`, className)}
    >
      {children}
    </div>
  );
}
