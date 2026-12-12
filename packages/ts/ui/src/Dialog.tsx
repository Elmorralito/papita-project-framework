import {
  createContext,
  useContext,
  useEffect,
  useId,
  useMemo,
  useRef,
  type KeyboardEvent,
  type MouseEvent,
  type ReactNode,
  type RefObject,
} from "react";
import { createPortal } from "react-dom";

import { IconButton } from "./Button.js";
import { cx, useIsomorphicLayoutEffect } from "./internal.js";

export type DialogSize = "sm" | "md" | "lg";

export interface DialogProps {
  open: boolean;
  /** Called on Escape, the close button, or a backdrop click. The parent owns `open`. */
  onClose: () => void;
  /** Visible heading; the dialog is labelled by it. */
  title: ReactNode;
  /** Optional supporting text referenced by `aria-describedby`. */
  description?: ReactNode | undefined;
  children?: ReactNode;
  /** Action row rendered below the body (buttons, typically). */
  footer?: ReactNode | undefined;
  size?: DialogSize | undefined;
  /** Use `alertdialog` semantics for confirmations that interrupt the user. */
  alert?: boolean | undefined;
  /** Element focused on open. Defaults to the first focusable element, then the dialog itself. */
  initialFocusRef?: RefObject<HTMLElement | null> | undefined;
  /** Element focused after close. Defaults to whatever had focus before opening. */
  finalFocusRef?: RefObject<HTMLElement | null> | undefined;
  /** Accessible name of the close button. */
  closeLabel?: string | undefined;
  hideCloseButton?: boolean | undefined;
  /** Close when the backdrop is clicked. Defaults to `true`, or `false` for `alert` dialogs. */
  closeOnBackdropClick?: boolean | undefined;
  /** Portal target. Defaults to `document.body`. */
  container?: Element | null | undefined;
  className?: string | undefined;
}

const FOCUSABLE = [
  "a[href]",
  "area[href]",
  "button:not([disabled])",
  'input:not([disabled]):not([type="hidden"])',
  "select:not([disabled])",
  "textarea:not([disabled])",
  "iframe",
  "audio[controls]",
  "video[controls]",
  '[contenteditable]:not([contenteditable="false"])',
  '[tabindex]:not([tabindex="-1"])',
].join(",");

function focusableWithin(root: HTMLElement): HTMLElement[] {
  return [...root.querySelectorAll<HTMLElement>(FOCUSABLE)].filter(
    (el) => !el.hasAttribute("hidden") && el.closest("[inert],[aria-hidden='true']") === null,
  );
}

interface OpenDialog {
  panel: HTMLElement;
  /** `useId` of every dialog this one is rendered inside. */
  ancestors: readonly string[];
  /** Focused when this dialog closes (unless `finalFocusRef` is set). */
  restore: HTMLElement | null;
}

/**
 * Open dialogs, topmost last: a nested dialog always sits above its ancestors, otherwise the
 * most recently opened is on top. Only the topmost answers a stray Escape.
 */
const openDialogs: OpenDialog[] = [];

const DialogAncestorsContext = createContext<readonly string[]>([]);

let scrollLocks = 0;
let savedOverflow = "";
let savedPaddingRight = "";

function lockScroll(): () => void {
  const body = document.body;
  if (scrollLocks === 0) {
    savedOverflow = body.style.overflow;
    savedPaddingRight = body.style.paddingRight;
    const scrollbar = window.innerWidth - document.documentElement.clientWidth;
    if (scrollbar > 0) body.style.paddingRight = `${String(scrollbar)}px`;
    body.style.overflow = "hidden";
  }
  scrollLocks += 1;
  let released = false;
  return () => {
    if (released) return;
    released = true;
    scrollLocks -= 1;
    if (scrollLocks === 0) {
      body.style.overflow = savedOverflow;
      body.style.paddingRight = savedPaddingRight;
    }
  };
}

function CloseIcon(): ReactNode {
  return (
    <svg viewBox="0 0 16 16" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="1.75">
      <path d="M3.5 3.5l9 9m0-9l-9 9" strokeLinecap="round" />
    </svg>
  );
}

/**
 * Modal dialog rendered in a portal: `role="dialog"` (or `alertdialog`) with `aria-modal`,
 * labelled by its title, focus trapped inside, Escape to close, focus restored on close and
 * body scroll locked while open. Nested dialogs close one at a time.
 */
export function Dialog({
  open,
  onClose,
  title,
  description,
  children,
  footer,
  size = "md",
  alert = false,
  initialFocusRef,
  finalFocusRef,
  closeLabel = "Close",
  hideCloseButton = false,
  closeOnBackdropClick,
  container,
  className,
}: DialogProps): ReactNode {
  const baseId = useId();
  const titleId = `${baseId}-title`;
  const descriptionId = description === undefined || description === null ? undefined : `${baseId}-description`;
  const ancestors = useContext(DialogAncestorsContext);
  const lineage = useMemo(() => [...ancestors, baseId], [ancestors, baseId]);
  const panelRef = useRef<HTMLDivElement>(null);
  const onCloseRef = useRef(onClose);
  const focusRefs = useRef({ initialFocusRef, finalFocusRef });
  useIsomorphicLayoutEffect(() => {
    onCloseRef.current = onClose;
    focusRefs.current = { initialFocusRef, finalFocusRef };
  });

  useEffect(() => {
    if (!open) return;
    const panel = panelRef.current;
    if (panel === null) return;
    const previous = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const releaseScroll = lockScroll();
    const entry: OpenDialog = { panel, ancestors, restore: previous };

    const target = focusRefs.current.initialFocusRef?.current ?? focusableWithin(panel)[0] ?? panel;
    // Dialogs nested inside this one that opened in the same commit ran their effects first:
    // slot in beneath them and hand them this dialog's focus target as their restore point.
    const firstNested = openDialogs.findIndex((other) => other.ancestors.includes(baseId));
    const nested = openDialogs[firstNested];
    if (nested === undefined) {
      openDialogs.push(entry);
      target.focus();
    } else {
      entry.restore = nested.restore;
      nested.restore = target;
      openDialogs.splice(firstNested, 0, entry);
    }

    const onFocusIn = (event: FocusEvent): void => {
      const node = event.target;
      if (!(node instanceof Node) || panel.contains(node)) return;
      // Another (nested) modal owns focus; leave it alone.
      if (node instanceof Element && node.closest("[aria-modal='true']") !== null) return;
      (focusableWithin(panel)[0] ?? panel).focus();
    };
    document.addEventListener("focusin", onFocusIn);

    // Escape pressed while focus is outside every modal (e.g. on <body> after a click on a
    // scrollbar); keys inside a panel are handled by its own onKeyDown, and keys inside a
    // foreign modal belong to it.
    const onDocumentKeyDown = (event: globalThis.KeyboardEvent): void => {
      if (event.key !== "Escape" || event.defaultPrevented) return;
      if (openDialogs[openDialogs.length - 1]?.panel !== panel) return;
      const node = event.target;
      if (node instanceof Node && panel.contains(node)) return;
      if (node instanceof Element && node.closest("[aria-modal='true']") !== null) return;
      event.preventDefault();
      onCloseRef.current();
    };
    document.addEventListener("keydown", onDocumentKeyDown);

    return () => {
      document.removeEventListener("keydown", onDocumentKeyDown);
      const index = openDialogs.indexOf(entry);
      if (index >= 0) openDialogs.splice(index, 1);
      // A dialog still open must not restore focus into this panel once it is gone.
      for (const other of openDialogs) {
        if (other.restore !== null && panel.contains(other.restore)) other.restore = entry.restore;
      }
      document.removeEventListener("focusin", onFocusIn);
      releaseScroll();
      const restore = focusRefs.current.finalFocusRef?.current ?? entry.restore;
      if (restore?.isConnected) restore.focus();
    };
  }, [open]);

  if (!open || typeof document === "undefined") return null;

  const handleKeyDown = (event: KeyboardEvent<HTMLDivElement>): void => {
    const panel = panelRef.current;
    if (panel === null) return;
    if (event.key === "Escape") {
      event.stopPropagation();
      event.preventDefault();
      onCloseRef.current();
      return;
    }
    if (event.key !== "Tab") return;
    const items = focusableWithin(panel);
    const first = items[0];
    const last = items[items.length - 1];
    const active = document.activeElement;
    if (first === undefined || last === undefined) {
      event.preventDefault();
      panel.focus();
      return;
    }
    if (event.shiftKey && (active === first || active === panel)) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && active === last) {
      event.preventDefault();
      first.focus();
    }
  };

  const backdropCloses = closeOnBackdropClick ?? !alert;
  const handleBackdrop = (event: MouseEvent<HTMLDivElement>): void => {
    if (event.target !== event.currentTarget) return;
    // Otherwise the browser moves focus to <body>, out of the trap.
    event.preventDefault();
    if (backdropCloses) onCloseRef.current();
  };

  return createPortal(
    <DialogAncestorsContext value={lineage}>
      <div className="papita-dialog__backdrop" onMouseDown={handleBackdrop}>
        <div
          ref={panelRef}
          role={alert ? "alertdialog" : "dialog"}
          aria-modal="true"
          aria-labelledby={titleId}
          aria-describedby={descriptionId}
          tabIndex={-1}
          className={cx("papita-dialog", `papita-dialog--${size}`, className)}
          onKeyDown={handleKeyDown}
        >
          <div className="papita-dialog__header">
            <h2 id={titleId} className="papita-dialog__title">
              {title}
            </h2>
            {hideCloseButton ? null : (
              <IconButton label={closeLabel} size="sm" className="papita-dialog__close" onClick={() => onCloseRef.current()}>
                <CloseIcon />
              </IconButton>
            )}
          </div>
          {descriptionId !== undefined ? (
            <p id={descriptionId} className="papita-dialog__description">
              {description}
            </p>
          ) : null}
          <div className="papita-dialog__body">{children}</div>
          {footer === undefined || footer === null ? null : <div className="papita-dialog__footer">{footer}</div>}
        </div>
      </div>
    </DialogAncestorsContext>,
    container ?? document.body,
  );
}
