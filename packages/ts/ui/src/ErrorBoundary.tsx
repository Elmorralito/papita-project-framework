import { Component, type ErrorInfo, type ReactNode } from "react";

export interface ErrorBoundaryFallbackProps {
  error: unknown;
  /** Clear the error and render `children` again. */
  reset: () => void;
}

export interface ErrorBoundaryProps {
  children?: ReactNode;
  fallback: (props: ErrorBoundaryFallbackProps) => ReactNode;
  /** Report the error (logging/telemetry). Do not render `info.componentStack` to users. */
  onError?: ((error: unknown, info: ErrorInfo) => void) | undefined;
  /** Called after `reset()`, e.g. to refetch data before children render again. */
  onReset?: (() => void) | undefined;
  /** Resets automatically when any value changes (compared with `Object.is`), e.g. the route. */
  resetKeys?: readonly unknown[] | undefined;
}

interface ErrorBoundaryState {
  hasError: boolean;
  error: unknown;
}

function keysChanged(a: readonly unknown[] = [], b: readonly unknown[] = []): boolean {
  return a.length !== b.length || a.some((value, index) => !Object.is(value, b[index]));
}

/**
 * Catches render errors below it and renders `fallback({ error, reset })` instead.
 *
 * @example
 * <ErrorBoundary fallback={({ error, reset }) => <ErrorPanel error={error} onRetry={reset} />}>
 *   <Page />
 * </ErrorBoundary>
 */
export class ErrorBoundary extends Component<ErrorBoundaryProps, ErrorBoundaryState> {
  override state: ErrorBoundaryState = { hasError: false, error: null };

  static getDerivedStateFromError(error: unknown): ErrorBoundaryState {
    return { hasError: true, error };
  }

  override componentDidCatch(error: unknown, info: ErrorInfo): void {
    this.props.onError?.(error, info);
  }

  override componentDidUpdate(previous: ErrorBoundaryProps, previousState: ErrorBoundaryState): void {
    // Only an error that was already showing is reset; an error thrown by the render that
    // changed the keys must stay caught instead of resetting (and re-throwing) at once.
    if (previousState.hasError && this.state.hasError && keysChanged(previous.resetKeys, this.props.resetKeys)) {
      this.reset();
    }
  }

  reset = (): void => {
    this.props.onReset?.();
    this.setState({ hasError: false, error: null });
  };

  override render(): ReactNode {
    if (this.state.hasError) return this.props.fallback({ error: this.state.error, reset: this.reset });
    return this.props.children;
  }
}
