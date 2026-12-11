import type { ComponentPropsWithRef, ReactNode } from "react";

import { useFormFieldControl } from "./FormField.js";
import { cx } from "./internal.js";

export interface InputProps extends ComponentPropsWithRef<"input"> {
  /** Marks the input invalid when used outside a {@link FormField} (which sets it from `error`). */
  invalid?: boolean | undefined;
}

/** Token-styled text input; picks up id and ARIA wiring from an enclosing `FormField`. */
export function Input({ className, invalid, id, ...rest }: InputProps): ReactNode {
  const wiring = useFormFieldControl({
    id,
    "aria-describedby": rest["aria-describedby"],
    "aria-invalid": invalid === true ? true : rest["aria-invalid"],
  });
  return <input {...rest} {...wiring} className={cx("papita-input", className)} />;
}
