import { vi } from "vitest";

import type { FetchLike } from "../src/index.js";

export type Reply = Response | Error | ((init: RequestInit) => Response | Promise<Response>);

export interface FetchMock {
  fetch: FetchLike;
  calls: { url: string; init: RequestInit }[];
  headers(index?: number): Headers;
}

export function mockFetch(...replies: Reply[]): FetchMock {
  const calls: { url: string; init: RequestInit }[] = [];
  const fn = vi.fn<FetchLike>(async (url, init) => {
    calls.push({ url, init });
    const reply = replies.shift();
    if (reply === undefined) throw new Error("mockFetch: no reply queued");
    if (reply instanceof Error) throw reply;
    if (typeof reply === "function") return reply(init);
    return reply;
  });
  return {
    fetch: fn,
    calls,
    headers: (index = 0) => new Headers(calls[index]?.init.headers),
  };
}

export function json(body: unknown, init: ResponseInit = {}): Response {
  const headers = new Headers(init.headers);
  if (!headers.has("Content-Type")) headers.set("Content-Type", "application/json");
  return new Response(JSON.stringify(body), { ...init, headers });
}

export function envelope(
  status: number,
  code: string,
  message: string,
  extra: { details?: Record<string, unknown>; correlation_id?: string | null } = {},
  headers?: HeadersInit,
): Response {
  return json({ error: { error_code: code, message, ...extra } }, headers ? { status, headers } : { status });
}

/** Never-settling fetch that rejects when its signal aborts. */
export function hangingReply(): Reply {
  return (init) =>
    new Promise<Response>((_, reject) => {
      const signal = init.signal;
      signal?.addEventListener("abort", () => reject(signal.reason), { once: true });
    });
}
