import type { ComponentPropsWithRef, KeyboardEvent, ReactNode } from "react";

import { Input } from "./Input.js";
import { cx } from "./internal.js";

export interface NumberCellInputProps
  extends Omit<ComponentPropsWithRef<"input">, "value" | "defaultValue" | "onChange" | "type" | "aria-label"> {
  /** The raw text being edited; parse it with `parseDecimal` from `@papita/web-core`. */
  value: string;
  onValueChange: (value: string) => void;
  /** Required: a table cell has no visible label. Include the unit ("Discount percent, row 2"). */
  "aria-label": string;
  /** Called on Enter (outside IME composition), e.g. to save the row. */
  onCommit?: (() => void) | undefined;
  /** Visual unit after the value (`%`, a currency code); describe it in `aria-label` too. */
  suffix?: ReactNode;
  /** Marks an unsaved edit. The cue is visual, so also report pending changes elsewhere. */
  dirty?: boolean | undefined;
  invalid?: boolean | undefined;
}

/**
 * Compact text input for numbers inside a table cell. It stays `type="text"` with
 * `inputMode="decimal"` so locale separators are typed as-is and parsed explicitly, rather than
 * coerced by `type="number"`.
 */
export function NumberCellInput({
  value,
  onValueChange,
  onCommit,
  suffix,
  dirty = false,
  invalid = false,
  className,
  onKeyDown,
  inputMode = "decimal",
  ...rest
}: NumberCellInputProps): ReactNode {
  if (typeof rest["aria-label"] !== "string" || rest["aria-label"].trim() === "") {
    throw new TypeError("NumberCellInput: `aria-label` must be a non-empty string.");
  }
  const handleKeyDown = (event: KeyboardEvent<HTMLInputElement>): void => {
    onKeyDown?.(event);
    if (event.defaultPrevented || onCommit === undefined) return;
    if (event.key === "Enter" && !event.nativeEvent.isComposing) {
      event.preventDefault();
      onCommit();
    }
  };
  return (
    <span
      className={cx("papita-cell-input", className)}
      data-dirty={dirty || undefined}
      data-invalid={invalid || undefined}
    >
      <Input
        {...rest}
        type="text"
        inputMode={inputMode}
        autoComplete="off"
        spellCheck={false}
        value={value}
        invalid={invalid}
        className="papita-cell-input__control"
        onChange={(event) => onValueChange(event.target.value)}
        onKeyDown={handleKeyDown}
      />
      {suffix !== undefined && suffix !== null ? (
        <span className="papita-cell-input__suffix" aria-hidden="true">
          {suffix}
        </span>
      ) : null}
    </span>
  );
}

export interface CalculatedCellProps {
  /** Already formatted value (`formatDecimal` from `@papita/web-core`). */
  value: ReactNode;
  /** Secondary line, e.g. the net amount before tax. */
  sublabel?: ReactNode;
  /** De-emphasize, e.g. while inputs are incomplete. */
  muted?: boolean | undefined;
  className?: string | undefined;
}

/** Read-only derived value (line total, subtotal) aligned for numbers. */
export function CalculatedCell({ value, sublabel, muted = false, className }: CalculatedCellProps): ReactNode {
  return (
    <span className={cx("papita-calculated", muted && "papita-calculated--muted", className)}>
      <span className="papita-calculated__value">{value}</span>
      {sublabel !== undefined && sublabel !== null ? (
        <span className="papita-calculated__sublabel">{sublabel}</span>
      ) : null}
    </span>
  );
}
