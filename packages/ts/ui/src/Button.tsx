import type { ComponentPropsWithRef, MouseEvent, ReactNode } from "react";

import { cx } from "./internal.js";

export type ButtonVariant = "primary" | "secondary" | "ghost" | "danger";
export type ButtonSize = "sm" | "md" | "lg";

export interface ButtonProps extends ComponentPropsWithRef<"button"> {
  variant?: ButtonVariant | undefined;
  size?: ButtonSize | undefined;
  /** Shows a spinner, sets `aria-busy` and disables the button so a submit cannot fire twice. */
  loading?: boolean | undefined;
}

function Spinner(): ReactNode {
  return <span className="papita-spinner" aria-hidden="true" />;
}

/**
 * Token-styled button. Defaults to `type="button"` so it never submits a form by accident;
 * pass `type="submit"` explicitly.
 */
export function Button({
  variant = "primary",
  size = "md",
  loading = false,
  disabled,
  type = "button",
  className,
  children,
  onClick,
  ...rest
}: ButtonProps): ReactNode {
  const handleClick = (event: MouseEvent<HTMLButtonElement>): void => {
    if (loading) {
      event.preventDefault();
      return;
    }
    onClick?.(event);
  };
  return (
    <button
      {...rest}
      type={type}
      className={cx("papita-button", `papita-button--${variant}`, `papita-button--${size}`, className)}
      disabled={Boolean(disabled) || loading}
      aria-busy={loading || undefined}
      onClick={handleClick}
    >
      {loading ? <Spinner /> : null}
      <span className="papita-button__label">{children}</span>
    </button>
  );
}

export interface IconButtonProps extends Omit<ButtonProps, "aria-label" | "aria-labelledby" | "children"> {
  /** Accessible name; required because the button shows only an icon. */
  label: string;
  /** Decorative icon (hidden from assistive technology). */
  children: ReactNode;
}

/** Square icon-only button whose required `label` becomes its `aria-label`. */
export function IconButton({ label, children, className, variant = "ghost", ...rest }: IconButtonProps): ReactNode {
  if (typeof label !== "string" || label.trim() === "") {
    throw new TypeError("IconButton: `label` must be a non-empty string.");
  }
  return (
    <Button {...rest} variant={variant} aria-label={label} className={cx("papita-icon-button", className)}>
      <span className="papita-icon-button__icon" aria-hidden="true">
        {children}
      </span>
    </Button>
  );
}
