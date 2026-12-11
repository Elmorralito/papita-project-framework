import { cleanup, render, screen } from "@testing-library/react";
import { userEvent } from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ErrorBoundary, ErrorPanel } from "../src/index.js";

let shouldThrow = true;

function Flaky() {
  if (shouldThrow) throw new Error("render exploded with internal detail");
  return <p>Recovered</p>;
}

beforeEach(() => {
  shouldThrow = true;
  vi.spyOn(console, "error").mockImplementation(() => undefined);
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("ErrorBoundary", () => {
  it("renders the fallback with the error and reports it", () => {
    const onError = vi.fn();
    render(
      <ErrorBoundary fallback={({ error }) => <p>Caught: {(error as Error).name}</p>} onError={onError}>
        <Flaky />
      </ErrorBoundary>,
    );
    expect(screen.getByText("Caught: Error")).toBeTruthy();
    expect(onError).toHaveBeenCalledTimes(1);
    expect(onError.mock.calls[0]?.[0]).toBeInstanceOf(Error);
  });

  it("renders children when nothing throws", () => {
    shouldThrow = false;
    render(
      <ErrorBoundary fallback={() => <p>fallback</p>}>
        <Flaky />
      </ErrorBoundary>,
    );
    expect(screen.getByText("Recovered")).toBeTruthy();
  });

  it("reset() re-renders children and calls onReset", async () => {
    const onReset = vi.fn();
    const user = userEvent.setup();
    render(
      <ErrorBoundary fallback={({ error, reset }) => <ErrorPanel error={error} onRetry={reset} />} onReset={onReset}>
        <Flaky />
      </ErrorBoundary>,
    );
    expect(screen.getByRole("alert").textContent).not.toContain("internal detail");
    shouldThrow = false;
    await user.click(screen.getByRole("button", { name: "Try again" }));
    expect(onReset).toHaveBeenCalledTimes(1);
    expect(screen.getByText("Recovered")).toBeTruthy();
  });

  it("resets when resetKeys change", () => {
    const tree = (key: string) => (
      <ErrorBoundary fallback={() => <p>fallback</p>} resetKeys={[key]}>
        <Flaky />
      </ErrorBoundary>
    );
    const { rerender } = render(tree("a"));
    expect(screen.getByText("fallback")).toBeTruthy();
    rerender(tree("a"));
    expect(screen.getByText("fallback")).toBeTruthy();
    shouldThrow = false;
    rerender(tree("b"));
    expect(screen.getByText("Recovered")).toBeTruthy();
  });

  it("keeps the fallback when the render that changes resetKeys throws", () => {
    shouldThrow = false;
    const onError = vi.fn();
    const onReset = vi.fn();
    const tree = (key: string) => (
      <ErrorBoundary fallback={() => <p>fallback</p>} resetKeys={[key]} onError={onError} onReset={onReset}>
        <Flaky />
      </ErrorBoundary>
    );
    const { rerender } = render(tree("a"));
    expect(screen.getByText("Recovered")).toBeTruthy();
    shouldThrow = true;
    rerender(tree("b"));
    expect(screen.getByText("fallback")).toBeTruthy();
    expect(onReset).not.toHaveBeenCalled();
    expect(onError).toHaveBeenCalledTimes(1);

    shouldThrow = false;
    rerender(tree("c"));
    expect(screen.getByText("Recovered")).toBeTruthy();
    expect(onReset).toHaveBeenCalledTimes(1);
  });
});
