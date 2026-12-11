import { CORRELATION_ID_PATTERN, isApiError } from "@papita/web-core";
import { useEffect, useRef, useState, type ReactNode } from "react";

import { Button } from "./Button.js";
import { cx, useFocusOnChange } from "./internal.js";

export interface ErrorPanelLabels {
  title: string;
  /** Shown for anything that is not an `ApiError` (and for ones without a message). */
  generic: string;
  correlationId: string;
  copy: string;
  copied: string;
  copyFailed: string;
  retry: string;
}

export const DEFAULT_ERROR_PANEL_LABELS: Readonly<ErrorPanelLabels> = Object.freeze({
  title: "Something went wrong",
  generic: "An unexpected error occurred. Please try again.",
  correlationId: "Reference",
  copy: "Copy reference",
  copied: "Copied",
  copyFailed: "Copy failed; select the reference manually.",
  retry: "Try again",
});

export interface ErrorPanelProps {
  /** Anything caught: `ApiError`, `Error`, or an arbitrary thrown value. Nothing renders for `null`/`undefined`. */
  error: unknown;
  /** Heading override (defaults to `labels.title`). */
  title?: ReactNode | undefined;
  /**
   * Map an error to user-facing text (e.g. by `errorCode`, through i18n). Return `null`/`undefined`
   * to use the default: the `ApiError` envelope message, otherwise `labels.generic`.
   */
  describe?: ((error: unknown) => ReactNode | null | undefined) | undefined;
  labels?: Partial<ErrorPanelLabels> | undefined;
  onRetry?: (() => void) | undefined;
  /** Move focus to the panel when it appears or the error changes. Defaults to `true`. */
  autoFocus?: boolean | undefined;
  className?: string | undefined;
}

type CopyState = "idle" | "copied" | "failed";

function correlationIdOf(error: unknown): string | null {
  if (!isApiError(error)) return null;
  const id = error.correlationId;
  return typeof id === "string" && CORRELATION_ID_PATTERN.test(id) ? id : null;
}

function defaultMessage(error: unknown, generic: string): string {
  if (isApiError(error) && typeof error.message === "string" && error.message.trim() !== "") return error.message;
  return generic;
}

/**
 * Accessible error summary. Shows a safe message and, for API errors, a copyable correlation id
 * for support. It never renders stack traces, `cause`, `details` or a plain `Error.message`,
 * which can carry internals; `ApiError.message` is user-safe by contract.
 */
export function ErrorPanel({
  error,
  title,
  describe,
  labels,
  onRetry,
  autoFocus = true,
  className,
}: ErrorPanelProps): ReactNode {
  const text = { ...DEFAULT_ERROR_PANEL_LABELS, ...labels };
  const ref = useRef<HTMLDivElement>(null);
  const [copyState, setCopyState] = useState<CopyState>("idle");
  const active = error !== null && error !== undefined;
  useFocusOnChange(ref, error, autoFocus && active);

  useEffect(() => {
    setCopyState("idle");
  }, [error]);

  if (!active) return null;

  const correlationId = correlationIdOf(error);
  const message = describe?.(error) ?? defaultMessage(error, text.generic);
  const clipboard = typeof navigator === "undefined" ? undefined : navigator.clipboard;

  const copy = async (): Promise<void> => {
    if (correlationId === null || clipboard === undefined) return;
    try {
      await clipboard.writeText(correlationId);
      setCopyState("copied");
    } catch {
      setCopyState("failed");
    }
  };

  return (
    <div ref={ref} role="alert" tabIndex={-1} className={cx("papita-error-panel", className)}>
      <p className="papita-error-panel__title">{title ?? text.title}</p>
      <div className="papita-error-panel__message">{message}</div>
      {correlationId === null ? null : (
        <div className="papita-error-panel__reference">
          <span className="papita-error-panel__reference-label">{text.correlationId}: </span>
          <code className="papita-error-panel__reference-id">{correlationId}</code>
          {clipboard === undefined ? null : (
            <Button variant="ghost" size="sm" onClick={() => void copy()}>
              {text.copy}
            </Button>
          )}
          <span className="papita-visually-hidden" role="status" aria-live="polite">
            {copyState === "copied" ? text.copied : copyState === "failed" ? text.copyFailed : ""}
          </span>
        </div>
      )}
      {onRetry === undefined ? null : (
        <div className="papita-error-panel__actions">
          <Button variant="secondary" onClick={onRetry}>
            {text.retry}
          </Button>
        </div>
      )}
    </div>
  );
}
