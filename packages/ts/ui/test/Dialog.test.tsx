import { cleanup, render, screen } from "@testing-library/react";
import { userEvent } from "@testing-library/user-event";
import { StrictMode, useRef, useState } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { Button, Dialog, type DialogProps } from "../src/index.js";

afterEach(cleanup);

type HarnessProps = Partial<Omit<DialogProps, "open" | "onClose">> & { onClose?: () => void };

function Harness({ onClose, children, ...props }: HarnessProps) {
  const [open, setOpen] = useState(false);
  return (
    <div data-testid="app">
      <button type="button" onClick={() => setOpen(true)}>
        Open
      </button>
      <button type="button">Outside</button>
      <Dialog
        title="Edit item"
        {...props}
        open={open}
        onClose={() => {
          onClose?.();
          setOpen(false);
        }}
      >
        {children ?? (
          <>
            <input aria-label="Name" />
            <button type="button">Save</button>
          </>
        )}
      </Dialog>
    </div>
  );
}

async function openDialog(props: HarnessProps = {}) {
  const user = userEvent.setup();
  render(<Harness {...props} />);
  await user.click(screen.getByRole("button", { name: "Open" }));
  return { user, dialog: screen.getByRole(props.alert ? "alertdialog" : "dialog") };
}

describe("Dialog", () => {
  it("renders nothing while closed", () => {
    render(<Harness />);
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("is a modal dialog labelled by its title and described by its description", async () => {
    const { dialog } = await openDialog({ description: "Change the name." });
    expect(dialog.getAttribute("aria-modal")).toBe("true");
    expect(document.getElementById(dialog.getAttribute("aria-labelledby")!)?.textContent).toBe("Edit item");
    expect(document.getElementById(dialog.getAttribute("aria-describedby")!)?.textContent).toBe("Change the name.");
    expect(screen.getByRole("dialog", { name: "Edit item" })).toBe(dialog);
  });

  it("renders in a portal outside the app tree", async () => {
    const { dialog } = await openDialog();
    expect(screen.getByTestId("app").contains(dialog)).toBe(false);
    expect(dialog.closest(".papita-dialog__backdrop")?.parentElement).toBe(document.body);
  });

  it("moves focus inside on open and traps Tab / Shift+Tab", async () => {
    const { user, dialog } = await openDialog();
    const close = screen.getByRole("button", { name: "Close" });
    const name = screen.getByRole("textbox", { name: "Name" });
    const save = screen.getByRole("button", { name: "Save" });
    expect(document.activeElement).toBe(close);

    await user.tab();
    expect(document.activeElement).toBe(name);
    await user.tab();
    expect(document.activeElement).toBe(save);
    await user.tab();
    expect(document.activeElement).toBe(close);
    await user.tab({ shift: true });
    expect(document.activeElement).toBe(save);
    expect(dialog.contains(document.activeElement)).toBe(true);
  });

  it("honours initialFocusRef", async () => {
    function WithInitial() {
      const ref = useRef<HTMLInputElement>(null);
      return (
        <Dialog open title="T" onClose={() => undefined} initialFocusRef={ref}>
          <button type="button">First</button>
          <input ref={ref} aria-label="Target" />
        </Dialog>
      );
    }
    render(<WithInitial />);
    expect(document.activeElement).toBe(screen.getByRole("textbox", { name: "Target" }));
  });

  it("focuses the dialog itself when nothing inside is focusable, and keeps it there", async () => {
    const user = userEvent.setup();
    render(
      <Dialog open title="Info" onClose={() => undefined} hideCloseButton>
        <p>Read only</p>
      </Dialog>,
    );
    const dialog = screen.getByRole("dialog");
    expect(document.activeElement).toBe(dialog);
    await user.tab();
    expect(document.activeElement).toBe(dialog);
  });

  it("closes on Escape and restores focus to the trigger", async () => {
    const onClose = vi.fn();
    const { user } = await openDialog({ onClose });
    await user.keyboard("{Escape}");
    expect(onClose).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(document.activeElement).toBe(screen.getByRole("button", { name: "Open" }));
  });

  it("closes from the close button with a configurable label", async () => {
    const onClose = vi.fn();
    const { user } = await openDialog({ onClose, closeLabel: "Dismiss" });
    await user.click(screen.getByRole("button", { name: "Dismiss" }));
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("closes on backdrop click but not on clicks inside the panel", async () => {
    const onClose = vi.fn();
    const { user, dialog } = await openDialog({ onClose });
    await user.click(screen.getByRole("textbox", { name: "Name" }));
    expect(onClose).not.toHaveBeenCalled();
    await user.click(dialog.parentElement!);
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("alert dialogs use alertdialog and ignore backdrop clicks by default", async () => {
    const onClose = vi.fn();
    const { user, dialog } = await openDialog({ onClose, alert: true });
    await user.click(dialog.parentElement!);
    expect(onClose).not.toHaveBeenCalled();
  });

  it("keeps focus inside an alert dialog after a backdrop click, so Escape still closes it", async () => {
    const onClose = vi.fn();
    const { user, dialog } = await openDialog({ onClose, alert: true });
    await user.click(dialog.parentElement!);
    expect(dialog.contains(document.activeElement)).toBe(true);
    await user.keyboard("{Escape}");
    expect(onClose).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole("alertdialog")).toBeNull();
  });

  it("closes on Escape even when focus has left every panel", async () => {
    const onClose = vi.fn();
    const { user } = await openDialog({ onClose });
    (document.activeElement as HTMLElement).blur();
    expect(document.activeElement).toBe(document.body);
    await user.keyboard("{Escape}");
    expect(onClose).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("locks body scroll while open and restores it afterwards", async () => {
    document.body.style.overflow = "scroll";
    const { user } = await openDialog();
    expect(document.body.style.overflow).toBe("hidden");
    await user.keyboard("{Escape}");
    expect(document.body.style.overflow).toBe("scroll");
    document.body.style.overflow = "";
  });

  it("pulls focus back when it escapes the dialog", async () => {
    const { dialog } = await openDialog();
    screen.getByRole("button", { name: "Outside" }).focus();
    expect(dialog.contains(document.activeElement)).toBe(true);
  });

  it("restores focus to finalFocusRef when given", async () => {
    function WithFinal() {
      const [open, setOpen] = useState(true);
      const ref = useRef<HTMLButtonElement>(null);
      return (
        <>
          <button ref={ref} type="button">
            Landing
          </button>
          <Dialog open={open} title="T" onClose={() => setOpen(false)} finalFocusRef={ref} />
        </>
      );
    }
    const user = userEvent.setup();
    render(<WithFinal />);
    await user.keyboard("{Escape}");
    expect(document.activeElement).toBe(screen.getByRole("button", { name: "Landing" }));
  });

  it("closes nested dialogs one at a time and keeps the scroll lock until the last closes", async () => {
    function Nested() {
      const [outer, setOuter] = useState(true);
      const [inner, setInner] = useState(false);
      return (
        <Dialog open={outer} title="Outer" onClose={() => setOuter(false)}>
          <Button onClick={() => setInner(true)}>Open inner</Button>
          <Dialog open={inner} title="Inner" onClose={() => setInner(false)}>
            <button type="button">Inner action</button>
          </Dialog>
        </Dialog>
      );
    }
    const user = userEvent.setup();
    render(<Nested />);
    const openInner = screen.getByRole("button", { name: "Open inner" });
    await user.click(openInner);
    const inner = screen.getByRole("dialog", { name: "Inner" });
    expect(inner.contains(document.activeElement)).toBe(true);

    await user.keyboard("{Escape}");
    expect(screen.queryByRole("dialog", { name: "Inner" })).toBeNull();
    expect(screen.getByRole("dialog", { name: "Outer" })).toBeTruthy();
    expect(document.activeElement).toBe(openInner);
    expect(document.body.style.overflow).toBe("hidden");

    await user.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(document.body.style.overflow).toBe("");
  });

  it("closes only the topmost nested dialog on an Escape from outside every panel", async () => {
    function Nested() {
      const [outer, setOuter] = useState(true);
      const [inner, setInner] = useState(false);
      return (
        <Dialog open={outer} title="Outer" onClose={() => setOuter(false)}>
          <Button onClick={() => setInner(true)}>Open inner</Button>
          <Dialog open={inner} title="Inner" onClose={() => setInner(false)}>
            <button type="button">Inner action</button>
          </Dialog>
        </Dialog>
      );
    }
    const user = userEvent.setup();
    render(<Nested />);
    await user.click(screen.getByRole("button", { name: "Open inner" }));
    (document.activeElement as HTMLElement).blur();
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("dialog", { name: "Inner" })).toBeNull();
    expect(screen.getByRole("dialog", { name: "Outer" })).toBeTruthy();
    (document.activeElement as HTMLElement).blur();
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("treats a nested dialog as topmost when both open in the same commit", async () => {
    function NestedOnMount() {
      const [outer, setOuter] = useState(true);
      const [inner, setInner] = useState(true);
      return (
        <Dialog open={outer} title="Outer" onClose={() => setOuter(false)}>
          <button type="button">Outer action</button>
          <Dialog open={inner} title="Inner" onClose={() => setInner(false)}>
            <button type="button">Inner action</button>
          </Dialog>
        </Dialog>
      );
    }
    const user = userEvent.setup();
    render(<NestedOnMount />);
    const inner = screen.getByRole("dialog", { name: "Inner" });
    expect(inner.contains(document.activeElement)).toBe(true);

    (document.activeElement as HTMLElement).blur();
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("dialog", { name: "Inner" })).toBeNull();
    const outer = screen.getByRole("dialog", { name: "Outer" });
    expect(outer.contains(document.activeElement)).toBe(true);

    (document.activeElement as HTMLElement).blur();
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("restores focus to the trigger after same-commit nested dialogs close under StrictMode", async () => {
    function NestedOnMount() {
      const [outer, setOuter] = useState(true);
      const [inner, setInner] = useState(true);
      return (
        <Dialog open={outer} title="Outer" onClose={() => setOuter(false)}>
          <Dialog open={inner} title="Inner" onClose={() => setInner(false)}>
            <button type="button">Inner action</button>
          </Dialog>
        </Dialog>
      );
    }
    const trigger = document.createElement("button");
    document.body.append(trigger);
    trigger.focus();
    const user = userEvent.setup();
    render(
      <StrictMode>
        <NestedOnMount />
      </StrictMode>,
    );
    await user.keyboard("{Escape}");
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(document.activeElement).toBe(trigger);
    trigger.remove();
  });

  it("ignores an Escape from inside a foreign modal", async () => {
    const onClose = vi.fn();
    const { user } = await openDialog({ onClose });
    const foreign = document.createElement("div");
    foreign.setAttribute("aria-modal", "true");
    const foreignButton = document.createElement("button");
    foreign.appendChild(foreignButton);
    document.body.appendChild(foreign);
    try {
      foreignButton.focus();
      expect(document.activeElement).toBe(foreignButton);
      await user.keyboard("{Escape}");
      expect(onClose).not.toHaveBeenCalled();
      expect(screen.getByRole("dialog")).toBeTruthy();
    } finally {
      foreign.remove();
    }
  });

  it("renders a footer and size class", async () => {
    render(
      <Dialog open title="T" onClose={() => undefined} size="lg" footer={<Button>OK</Button>}>
        body
      </Dialog>,
    );
    const dialog = screen.getByRole("dialog");
    expect(dialog.classList.contains("papita-dialog--lg")).toBe(true);
    expect(dialog.querySelector(".papita-dialog__footer")?.textContent).toBe("OK");
  });

  it("portals into a custom container", () => {
    const container = document.createElement("div");
    document.body.appendChild(container);
    render(<Dialog open title="T" onClose={() => undefined} container={container} />);
    expect(container.querySelector("[role='dialog']")).not.toBeNull();
    container.remove();
  });
});
