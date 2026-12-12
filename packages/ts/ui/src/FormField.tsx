import {
  cloneElement,
  createContext,
  isValidElement,
  useContext,
  useId,
  type ReactElement,
  type ReactNode,
} from "react";

import { cx, joinIds } from "./internal.js";

/** Props a form control needs to be wired to its {@link FormField}. */
export interface FieldControlProps {
  id: string;
  "aria-describedby"?: string;
  "aria-invalid"?: true;
  "aria-required"?: true;
}

interface FieldContextValue {
  controlId: string;
  describedBy: string | undefined;
  invalid: boolean;
  required: boolean;
}

const FieldContext = createContext<FieldContextValue | null>(null);

export interface FormFieldProps {
  label: ReactNode;
  /** Help text, announced with the control through `aria-describedby`. */
  description?: ReactNode | undefined;
  /** Validation message; also sets `aria-invalid` on the control. */
  error?: ReactNode | undefined;
  /** Marks the control `aria-required` and shows a visual indicator. */
  required?: boolean | undefined;
  /** Use an existing control id instead of a generated one. */
  id?: string | undefined;
  className?: string | undefined;
  /**
   * The control. Native `input`/`select`/`textarea` elements and `@papita/ui` inputs are wired
   * automatically; for anything else pass a function that spreads the given props.
   */
  children: ReactNode | ((control: FieldControlProps) => ReactNode);
}

const NATIVE_CONTROLS = new Set(["input", "select", "textarea"]);

function hasContent(node: ReactNode): boolean {
  return node !== undefined && node !== null && node !== false && node !== "";
}

interface OwnControlProps {
  id?: string | undefined;
  "aria-describedby"?: string | undefined;
  "aria-invalid"?: unknown;
}

function isInvalidFlag(value: unknown): boolean {
  return value === true || value === "true";
}

function controlProps(field: FieldContextValue, own: OwnControlProps): FieldControlProps {
  const props: FieldControlProps = { id: own.id ?? field.controlId };
  const describedBy = joinIds(field.describedBy, own["aria-describedby"]);
  if (describedBy !== undefined) props["aria-describedby"] = describedBy;
  if (field.invalid || isInvalidFlag(own["aria-invalid"])) props["aria-invalid"] = true;
  if (field.required) props["aria-required"] = true;
  return props;
}

/**
 * Wiring for custom controls rendered inside a {@link FormField}: returns the id and ARIA
 * attributes to spread onto the focusable element, merged with the control's own values.
 * Outside a field it returns only what was passed in.
 */
export function useFormFieldControl(own: OwnControlProps = {}): Partial<FieldControlProps> {
  const field = useContext(FieldContext);
  if (field !== null) return controlProps(field, own);
  const props: Partial<FieldControlProps> = {};
  if (own.id !== undefined) props.id = own.id;
  if (own["aria-describedby"] !== undefined) props["aria-describedby"] = own["aria-describedby"];
  if (isInvalidFlag(own["aria-invalid"])) props["aria-invalid"] = true;
  return props;
}

/**
 * Label + control + description + error, linked with `useId`: the label targets the control,
 * description and error are referenced from `aria-describedby`, and an error sets `aria-invalid`.
 *
 * @example
 * <FormField label="Email" description="Used for sign-in." error={errors.email}>
 *   <Input type="email" name="email" />
 * </FormField>
 */
export function FormField({
  label,
  description,
  error,
  required = false,
  id,
  className,
  children,
}: FormFieldProps): ReactNode {
  const generated = useId();
  const controlId = id ?? `${generated}-control`;
  const labelId = `${generated}-label`;
  const descriptionId = hasContent(description) ? `${generated}-description` : undefined;
  const errorId = hasContent(error) ? `${generated}-error` : undefined;
  const field: FieldContextValue = {
    controlId,
    describedBy: joinIds(descriptionId, errorId),
    invalid: errorId !== undefined,
    required,
  };

  let control: ReactNode;
  if (typeof children === "function") {
    control = children(controlProps(field, {}));
  } else if (isValidElement(children) && typeof children.type === "string" && NATIVE_CONTROLS.has(children.type)) {
    const element = children as ReactElement<OwnControlProps>;
    control = cloneElement(element, controlProps(field, element.props));
  } else {
    control = children;
  }

  const labelFor = isValidElement(control) ? ((control.props as { id?: string }).id ?? controlId) : controlId;

  return (
    <div className={cx("papita-field", errorId !== undefined && "papita-field--invalid", className)}>
      <label id={labelId} htmlFor={labelFor} className="papita-field__label">
        {label}
        {required ? (
          <span className="papita-field__required" aria-hidden="true">
            {" *"}
          </span>
        ) : null}
      </label>
      {descriptionId !== undefined ? (
        <p id={descriptionId} className="papita-field__description">
          {description}
        </p>
      ) : null}
      <FieldContext.Provider value={field}>{control}</FieldContext.Provider>
      {errorId !== undefined ? (
        <p id={errorId} className="papita-field__error">
          {error}
        </p>
      ) : null}
    </div>
  );
}
