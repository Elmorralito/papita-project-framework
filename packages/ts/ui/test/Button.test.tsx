import { cleanup, render, screen } from "@testing-library/react";
import { userEvent } from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { Button, IconButton } from "../src/index.js";

afterEach(cleanup);

describe("Button", () => {
  it("defaults to a primary, medium, non-submitting button", () => {
    render(<Button>Save</Button>);
    const button = screen.getByRole("button", { name: "Save" });
    expect(button.getAttribute("type")).toBe("button");
    expect(button.className).toBe("papita-button papita-button--primary papita-button--md");
    expect(button.hasAttribute("aria-busy")).toBe(false);
  });

  it.each(["primary", "secondary", "ghost", "danger"] as const)("applies the %s variant", (variant) => {
    render(
      <Button variant={variant} size="lg" className="extra">
        Go
      </Button>,
    );
    const button = screen.getByRole("button");
    expect(button.classList.contains(`papita-button--${variant}`)).toBe(true);
    expect(button.classList.contains("papita-button--lg")).toBe(true);
    expect(button.classList.contains("extra")).toBe(true);
  });

  it("loading sets aria-busy, disables and blocks clicks", async () => {
    const onClick = vi.fn();
    render(
      <Button loading onClick={onClick}>
        Save
      </Button>,
    );
    const button = screen.getByRole("button", { name: "Save" });
    expect(button.getAttribute("aria-busy")).toBe("true");
    expect((button as HTMLButtonElement).disabled).toBe(true);
    expect(button.querySelector(".papita-spinner")?.getAttribute("aria-hidden")).toBe("true");
    await userEvent.click(button);
    expect(onClick).not.toHaveBeenCalled();
  });

  it("fires onClick and forwards refs and native props", async () => {
    const onClick = vi.fn();
    const ref = { current: null as HTMLButtonElement | null };
    render(
      <Button ref={ref} type="submit" onClick={onClick} data-testid="b">
        Send
      </Button>,
    );
    await userEvent.click(screen.getByRole("button"));
    expect(onClick).toHaveBeenCalledTimes(1);
    expect(ref.current?.getAttribute("type")).toBe("submit");
    expect(ref.current?.dataset["testid"]).toBe("b");
  });
});

describe("IconButton", () => {
  it("uses the required label as aria-label and hides the icon", () => {
    render(
      <IconButton label="Delete row">
        <svg data-testid="icon" />
      </IconButton>,
    );
    const button = screen.getByRole("button", { name: "Delete row" });
    expect(button.getAttribute("aria-label")).toBe("Delete row");
    expect(button.classList.contains("papita-icon-button")).toBe(true);
    expect(button.classList.contains("papita-button--ghost")).toBe(true);
    expect(screen.getByTestId("icon").closest("[aria-hidden='true']")).not.toBeNull();
  });

  it("rejects an empty label", () => {
    vi.spyOn(console, "error").mockImplementation(() => undefined);
    expect(() => render(<IconButton label=" ">x</IconButton>)).toThrow(TypeError);
    vi.restoreAllMocks();
  });
});
