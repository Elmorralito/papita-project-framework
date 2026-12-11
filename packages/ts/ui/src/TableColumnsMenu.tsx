import { useEffect, useId, useRef, useState, type ReactNode } from "react";

import { Button, IconButton } from "./Button.js";
import { cx } from "./internal.js";
import type { UseTablePreferencesResult } from "./useTablePreferences.js";

export interface TableColumnsMenuLabels {
  trigger: string;
  title: string;
  moveEarlier: (column: string) => string;
  moveLater: (column: string) => string;
  reset: string;
}

export const DEFAULT_TABLE_COLUMNS_MENU_LABELS: TableColumnsMenuLabels = {
  trigger: "Columns",
  title: "Show and order columns",
  moveEarlier: (column) => `Move ${column} earlier`,
  moveLater: (column) => `Move ${column} later`,
  reset: "Reset columns",
};

export interface TableColumnsMenuProps {
  /** The `useTablePreferences` result for the same table. */
  preferences: UseTablePreferencesResult;
  /** Visible name for each column id; ids without a name are shown as-is. */
  columnLabels: Readonly<Record<string, string>>;
  labels?: Partial<TableColumnsMenuLabels> | undefined;
  className?: string | undefined;
}

/**
 * Disclosure menu to show, hide and reorder columns. Required columns and the last visible column
 * cannot be hidden. Escape or a click outside closes it and returns focus to the trigger.
 */
export function TableColumnsMenu({ preferences, columnLabels, labels, className }: TableColumnsMenuProps): ReactNode {
  const text = { ...DEFAULT_TABLE_COLUMNS_MENU_LABELS, ...labels };
  const [open, setOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const panelId = useId();
  const titleId = useId();

  useEffect(() => {
    if (!open) return;
    const close = (restoreFocus: boolean): void => {
      setOpen(false);
      if (restoreFocus) triggerRef.current?.focus();
    };
    const onKeyDown = (event: globalThis.KeyboardEvent): void => {
      if (event.key === "Escape") {
        event.stopPropagation();
        close(true);
      }
    };
    const onPointerDown = (event: PointerEvent): void => {
      if (rootRef.current !== null && !rootRef.current.contains(event.target as Node)) close(false);
    };
    document.addEventListener("keydown", onKeyDown);
    document.addEventListener("pointerdown", onPointerDown);
    return () => {
      document.removeEventListener("keydown", onKeyDown);
      document.removeEventListener("pointerdown", onPointerDown);
    };
  }, [open]);

  const order = preferences.preferences.columnOrder;
  const visibleCount = preferences.visibleColumns.length;

  return (
    <div className={cx("papita-columns-menu", className)} ref={rootRef}>
      <Button
        ref={triggerRef}
        variant="secondary"
        size="sm"
        aria-expanded={open}
        aria-controls={panelId}
        onClick={() => setOpen((value) => !value)}
      >
        {text.trigger}
      </Button>
      <div className="papita-columns-menu__panel" id={panelId} role="group" aria-labelledby={titleId} hidden={!open}>
        <p className="papita-columns-menu__title" id={titleId}>
          {text.title}
        </p>
        <ul className="papita-columns-menu__list">
          {order.map((id, index) => {
            const name = columnLabels[id] ?? id;
            const visible = preferences.isColumnVisible(id);
            const locked = preferences.isColumnRequired(id) || (visible && visibleCount <= 1);
            return (
              <li key={id} className="papita-columns-menu__item">
                <label className="papita-columns-menu__label">
                  <input
                    type="checkbox"
                    checked={visible}
                    disabled={locked}
                    onChange={(event) => preferences.setColumnVisible(id, event.target.checked)}
                  />
                  <span>{name}</span>
                </label>
                <IconButton
                  size="sm"
                  label={text.moveEarlier(name)}
                  disabled={index === 0}
                  onClick={() => preferences.moveColumn(id, -1)}
                >
                  ↑
                </IconButton>
                <IconButton
                  size="sm"
                  label={text.moveLater(name)}
                  disabled={index === order.length - 1}
                  onClick={() => preferences.moveColumn(id, 1)}
                >
                  ↓
                </IconButton>
              </li>
            );
          })}
        </ul>
        <Button variant="ghost" size="sm" onClick={preferences.reset}>
          {text.reset}
        </Button>
      </div>
    </div>
  );
}
