import { ApiError } from "@papita/web-core";
import { act, cleanup, render, screen } from "@testing-library/react";
import { userEvent } from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { DEFAULT_ERROR_PANEL_LABELS, ErrorPanel, FocusAlert, StatusNotice } from "../src/index.js";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const CORRELATION_ID = "req-0123456789abcdef";

function apiError(overrides: Partial<ConstructorParameters<typeof ApiError>[0]> = {}): ApiError {
  return new ApiError({
    status: 409,
    errorCode: "CONFLICT",
    message: "This item was changed by someone else.",
    correlationId: CORRELATION_ID,
    ...overrides,
  });
}

describe("StatusNotice", () => {
  it.each(["ok", "warn", "block", "info"] as const)("is a polite live region with the %s tone", (tone) => {
    render(
      <StatusNotice tone={tone} title="Saved">
        All changes stored.
      </StatusNotice>,
    );
    const notice = screen.getByRole("status");
    expect(notice.getAttribute("aria-live")).toBe("polite");
    expect(notice.getAttribute("aria-atomic")).toBe("true");
    expect(notice.classList.contains(`papita-notice--${tone}`)).toBe(true);
    expect(notice.textContent).toContain("Saved");
    expect(notice.textContent).toContain("All changes stored.");
    expect(notice.querySelector(".papita-notice__icon")?.getAttribute("aria-hidden")).toBe("true");
  });

  it("defaults to info and renders actions", () => {
    render(<StatusNotice actions={<a href="/next">Continue</a>}>Heads up</StatusNotice>);
    const notice = screen.getByRole("status");
    expect(notice.classList.contains("papita-notice--info")).toBe(true);
    expect(screen.getByRole("link", { name: "Continue" })).toBeTruthy();
  });

  it("does not steal focus", () => {
    render(<StatusNotice>Quiet</StatusNotice>);
    expect(document.activeElement).toBe(document.body);
  });
});

describe("FocusAlert", () => {
  it("is an alert that takes focus on mount", () => {
    render(<FocusAlert>Fix the highlighted fields.</FocusAlert>);
    const alert = screen.getByRole("alert");
    expect(document.activeElement).toBe(alert);
    expect(alert.getAttribute("tabindex")).toBe("-1");
    expect(alert.classList.contains("papita-notice--block")).toBe(true);
  });

  it("re-focuses when focusKey changes", () => {
    const { rerender } = render(
      <>
        <button type="button">Elsewhere</button>
        <FocusAlert focusKey="a" tone="warn">
          First
        </FocusAlert>
      </>,
    );
    screen.getByRole("button").focus();
    rerender(
      <>
        <button type="button">Elsewhere</button>
        <FocusAlert focusKey="a" tone="warn">
          First
        </FocusAlert>
      </>,
    );
    expect(document.activeElement).toBe(screen.getByRole("button"));
    rerender(
      <>
        <button type="button">Elsewhere</button>
        <FocusAlert focusKey="b" tone="warn">
          Second
        </FocusAlert>
      </>,
    );
    expect(document.activeElement).toBe(screen.getByRole("alert"));
  });
});

describe("ErrorPanel", () => {
  it("renders nothing without an error", () => {
    const { container } = render(<ErrorPanel error={null} />);
    expect(container.innerHTML).toBe("");
  });

  it("shows the ApiError message and its correlation id, and takes focus", () => {
    render(<ErrorPanel error={apiError()} />);
    const panel = screen.getByRole("alert");
    expect(document.activeElement).toBe(panel);
    expect(panel.textContent).toContain(DEFAULT_ERROR_PANEL_LABELS.title);
    expect(panel.textContent).toContain("This item was changed by someone else.");
    expect(screen.getByText(CORRELATION_ID).tagName).toBe("CODE");
  });

  it("never renders stack traces, causes, details or plain Error messages", () => {
    const error = new Error("db password=hunter2 at internal/handler.ts:42");
    error.stack = "Error: boom\n    at secretFunction (/srv/app/internal.ts:10:5)";
    const api = apiError({
      details: { trace: "Traceback (most recent call last)" },
      cause: error,
    });
    api.stack = "ApiError\n    at fetchThing (/srv/app/client.ts:1:1)";

    const { container, rerender } = render(<ErrorPanel error={error} />);
    for (const forbidden of ["hunter2", "internal/handler", "secretFunction", "/srv/app"]) {
      expect(container.textContent).not.toContain(forbidden);
    }
    expect(container.textContent).toContain(DEFAULT_ERROR_PANEL_LABELS.generic);

    rerender(<ErrorPanel error={api} />);
    for (const forbidden of ["Traceback", "fetchThing", "secretFunction", "hunter2", "/srv/app"]) {
      expect(container.textContent).not.toContain(forbidden);
    }
  });

  it.each([["a thrown string"], [{ message: "object with message" }], [42]])(
    "uses the generic message for non-Error values (%j)",
    (value) => {
      const { container } = render(<ErrorPanel error={value} />);
      expect(container.textContent).toContain(DEFAULT_ERROR_PANEL_LABELS.generic);
      expect(container.textContent).not.toContain(String((value as { message?: string }).message ?? value));
    },
  );

  it("drops correlation ids that do not match the safe pattern", () => {
    const bad = apiError();
    Object.defineProperty(bad, "correlationId", { value: "<img src=x onerror=alert(1)>" });
    const { container } = render(<ErrorPanel error={bad} />);
    expect(container.querySelector("code")).toBeNull();
    expect(container.textContent).not.toContain("onerror");
  });

  it("copies the correlation id and announces the result", async () => {
    const writeText = vi.fn(async () => undefined);
    vi.stubGlobal("navigator", { clipboard: { writeText } });
    render(<ErrorPanel error={apiError()} />);
    await act(async () => {
      screen.getByRole("button", { name: DEFAULT_ERROR_PANEL_LABELS.copy }).click();
    });
    expect(writeText).toHaveBeenCalledWith(CORRELATION_ID);
    expect(screen.getByRole("status").textContent).toBe(DEFAULT_ERROR_PANEL_LABELS.copied);
  });

  it("announces copy failures", async () => {
    vi.stubGlobal("navigator", { clipboard: { writeText: vi.fn(async () => Promise.reject(new Error("denied"))) } });
    render(<ErrorPanel error={apiError()} labels={{ copy: "Copy", copyFailed: "Could not copy" }} />);
    await act(async () => {
      screen.getByRole("button", { name: "Copy" }).click();
    });
    expect(screen.getByRole("status").textContent).toBe("Could not copy");
  });

  it("hides the copy button when the clipboard API is unavailable", () => {
    vi.stubGlobal("navigator", {});
    render(<ErrorPanel error={apiError()} />);
    expect(screen.queryByRole("button", { name: DEFAULT_ERROR_PANEL_LABELS.copy })).toBeNull();
    expect(screen.getByText(CORRELATION_ID)).toBeTruthy();
  });

  it("supports describe(), custom title, labels, retry and autoFocus=false", async () => {
    const onRetry = vi.fn();
    const user = userEvent.setup();
    render(
      <ErrorPanel
        error={apiError({ correlationId: null })}
        title="Could not save"
        describe={(e) => (e instanceof ApiError && e.errorCode === "CONFLICT" ? "Reload and try again." : null)}
        labels={{ retry: "Retry" }}
        onRetry={onRetry}
        autoFocus={false}
      />,
    );
    const panel = screen.getByRole("alert");
    expect(document.activeElement).not.toBe(panel);
    expect(panel.textContent).toContain("Could not save");
    expect(panel.textContent).toContain("Reload and try again.");
    expect(panel.textContent).not.toContain("changed by someone else");
    expect(panel.querySelector("code")).toBeNull();
    await user.click(screen.getByRole("button", { name: "Retry" }));
    expect(onRetry).toHaveBeenCalledTimes(1);
  });

  it("falls back to the generic message for an ApiError with a blank message", () => {
    const { container } = render(<ErrorPanel error={apiError({ message: " " })} />);
    expect(container.textContent).toContain(DEFAULT_ERROR_PANEL_LABELS.generic);
  });
});
