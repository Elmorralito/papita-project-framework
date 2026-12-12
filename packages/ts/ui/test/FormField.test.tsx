import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import { FormField, Input, useFormFieldControl } from "../src/index.js";

afterEach(cleanup);

function describedBy(element: HTMLElement): string[] {
  return (element.getAttribute("aria-describedby") ?? "").split(" ").filter(Boolean);
}

function textOf(id: string): string | null | undefined {
  return document.getElementById(id)?.textContent;
}

describe("FormField", () => {
  it("labels the control and links description and error", () => {
    render(
      <FormField label="Email" description="Used for sign-in." error="Email is required.">
        <Input name="email" />
      </FormField>,
    );
    const input = screen.getByLabelText("Email");
    expect(input.tagName).toBe("INPUT");
    expect(input.classList.contains("papita-input")).toBe(true);
    expect(input.getAttribute("aria-invalid")).toBe("true");
    const ids = describedBy(input);
    expect(ids.map(textOf)).toEqual(["Used for sign-in.", "Email is required."]);
    expect(screen.getByText("Email is required.").closest(".papita-field--invalid")).not.toBeNull();
  });

  it("omits aria-invalid and describedby when there is nothing to describe", () => {
    render(
      <FormField label="Name">
        <Input />
      </FormField>,
    );
    const input = screen.getByLabelText("Name");
    expect(input.hasAttribute("aria-invalid")).toBe(false);
    expect(input.hasAttribute("aria-describedby")).toBe(false);
  });

  it("generates unique ids per field", () => {
    render(
      <>
        <FormField label="A" error="bad">
          <Input />
        </FormField>
        <FormField label="B" error="bad">
          <Input />
        </FormField>
      </>,
    );
    const a = screen.getByLabelText("A");
    const b = screen.getByLabelText("B");
    expect(a.id).not.toBe(b.id);
    expect(describedBy(a)).not.toEqual(describedBy(b));
  });

  it("merges the control's own id and aria-describedby", () => {
    render(
      <>
        <p id="hint">Extra hint</p>
        <FormField label="Code" error="Too short">
          <Input id="code" aria-describedby="hint" />
        </FormField>
      </>,
    );
    const input = screen.getByLabelText("Code");
    expect(input.id).toBe("code");
    expect(describedBy(input).map(textOf)).toEqual(["Too short", "Extra hint"]);
  });

  it("wires native select and textarea elements", () => {
    render(
      <>
        <FormField label="Size" required>
          <select>
            <option>S</option>
          </select>
        </FormField>
        <FormField label="Notes" description="Optional">
          <textarea />
        </FormField>
      </>,
    );
    const select = screen.getByLabelText(/Size/);
    expect(select.tagName).toBe("SELECT");
    expect(select.getAttribute("aria-required")).toBe("true");
    expect(describedBy(screen.getByLabelText("Notes")).map(textOf)).toEqual(["Optional"]);
  });

  it("supports a render function for custom controls", () => {
    render(
      <FormField label="Due date" error="Pick a date">
        {(control) => <input type="date" {...control} />}
      </FormField>,
    );
    const input = screen.getByLabelText("Due date");
    expect(input.getAttribute("aria-invalid")).toBe("true");
    expect(describedBy(input).map(textOf)).toEqual(["Pick a date"]);
  });

  it("exposes wiring to custom components through useFormFieldControl", () => {
    function Custom() {
      return <input data-testid="custom" {...useFormFieldControl()} />;
    }
    render(
      <FormField label="Custom" required>
        <Custom />
      </FormField>,
    );
    const input = screen.getByTestId("custom");
    expect(screen.getByLabelText(/Custom/)).toBe(input);
    expect(input.getAttribute("aria-required")).toBe("true");
  });

  it("marks the required indicator decorative", () => {
    render(
      <FormField label="Title" required>
        <Input />
      </FormField>,
    );
    expect(document.querySelector(".papita-field__required")?.getAttribute("aria-hidden")).toBe("true");
  });
});

describe("Input outside a FormField", () => {
  it("passes through id, describedby and invalid", () => {
    render(<Input aria-label="Search" id="q" aria-describedby="x" invalid />);
    const input = screen.getByLabelText("Search");
    expect(input.id).toBe("q");
    expect(input.getAttribute("aria-describedby")).toBe("x");
    expect(input.getAttribute("aria-invalid")).toBe("true");
  });

  it("sets nothing extra by default", () => {
    render(<Input aria-label="Plain" />);
    const input = screen.getByLabelText("Plain");
    expect(input.hasAttribute("aria-invalid")).toBe(false);
    expect(input.hasAttribute("id")).toBe(false);
  });
});
