import type { ComponentPropsWithRef, ReactNode } from "react";

import { cx } from "./internal.js";

export type NoticeTone = "ok" | "warn" | "block" | "info";

export interface StatusNoticeProps extends Omit<ComponentPropsWithRef<"div">, "title" | "role"> {
  tone?: NoticeTone | undefined;
  title?: ReactNode | undefined;
  /** Optional actions (links or buttons) rendered after the message. */
  actions?: ReactNode | undefined;
}

const TONE_GLYPHS: Record<NoticeTone, string> = { ok: "✓", warn: "!", block: "×", info: "i" };

/**
 * Non-interrupting feedback in a polite live region (`role="status"`). Keep the element mounted
 * and change its content so screen readers announce updates; use `FocusAlert` or `ErrorPanel`
 * when the user must act immediately. Tone is conveyed by an icon and the text, never by color alone.
 */
export function StatusNotice({ tone = "info", title, actions, className, children, ...rest }: StatusNoticeProps): ReactNode {
  return (
    <div
      {...rest}
      role="status"
      aria-live="polite"
      aria-atomic="true"
      className={cx("papita-notice", `papita-notice--${tone}`, className)}
    >
      <span className="papita-notice__icon" aria-hidden="true">
        {TONE_GLYPHS[tone]}
      </span>
      <div className="papita-notice__content">
        {title === undefined || title === null ? null : <p className="papita-notice__title">{title}</p>}
        {children === undefined || children === null ? null : <div className="papita-notice__message">{children}</div>}
        {actions === undefined || actions === null ? null : <div className="papita-notice__actions">{actions}</div>}
      </div>
    </div>
  );
}
