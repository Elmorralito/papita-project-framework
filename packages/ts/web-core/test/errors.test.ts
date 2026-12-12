import { describe, expect, it } from "vitest";

import {
  ApiError,
  apiErrorFromBody,
  apiErrorFromResponse,
  CORRELATION_HEADER,
  isApiError,
  parseRetryAfter,
} from "../src/index.js";

const noHeaders = new Headers();

describe("ApiError", () => {
  it("is an Error with frozen details and null defaults", () => {
    const error = new ApiError({ status: 400, errorCode: "BAD_REQUEST", message: "Bad." });
    expect(error).toBeInstanceOf(Error);
    expect(error.name).toBe("ApiError");
    expect(error.details).toEqual({});
    expect(Object.isFrozen(error.details)).toBe(true);
    expect(error.correlationId).toBeNull();
    expect(error.retryAfterSeconds).toBeNull();
    expect(error.cause).toBeUndefined();
  });

  it("keeps a cause when given", () => {
    const cause = new Error("inner");
    expect(new ApiError({ status: 0, errorCode: "X", message: "m", cause }).cause).toBe(cause);
  });
});

describe("isApiError", () => {
  it("accepts instances and structurally equivalent errors from another copy", () => {
    expect(isApiError(new ApiError({ status: 500, errorCode: "INTERNAL_ERROR", message: "m" }))).toBe(true);
    const foreign = Object.assign(new Error("m"), { name: "ApiError", status: 500, errorCode: "X" });
    expect(isApiError(foreign)).toBe(true);
  });

  it.each([null, undefined, "ApiError", {}, new Error("plain"), { name: "ApiError", status: 1, errorCode: "X" }])(
    "rejects %j",
    (value) => {
      expect(isApiError(value)).toBe(false);
    },
  );

  it("rejects errors named ApiError but missing fields", () => {
    expect(isApiError(Object.assign(new Error("m"), { name: "ApiError" }))).toBe(false);
  });
});

describe("apiErrorFromBody", () => {
  it("rejects malformed envelope fields", () => {
    const body = JSON.stringify({
      error: { error_code: "bad code with spaces", message: "leak", details: [], correlation_id: "x" },
    });
    const error = apiErrorFromBody(500, noHeaders, body);
    expect(error.errorCode).toBe("HTTP_500");
    expect(error.message).not.toContain("leak");
  });

  it("uses a generic message when the envelope message is empty, and drops non-object details", () => {
    const body = JSON.stringify({ error: { error_code: "NOT_FOUND", message: " ", details: ["x"] } });
    const error = apiErrorFromBody(404, noHeaders, body);
    expect(error.errorCode).toBe("NOT_FOUND");
    expect(error.message).toBe("Request failed (HTTP 404).");
    expect(error.details).toEqual({});
  });

  it("caps very long envelope messages", () => {
    const body = JSON.stringify({ error: { error_code: "X", message: "m".repeat(5000) } });
    expect(apiErrorFromBody(400, noHeaders, body).message).toHaveLength(500);
  });

  it("ignores correlation ids that do not match the backend pattern", () => {
    const headers = new Headers({ [CORRELATION_HEADER]: "<script>" });
    const body = JSON.stringify({ error: { error_code: "X", message: "m", correlation_id: "short" } });
    expect(apiErrorFromBody(400, headers, body).correlationId).toBeNull();
  });

  it("reads the legacy FastAPI detail list without input values", () => {
    const body = JSON.stringify({
      detail: [
        { loc: ["body", "email"], msg: "Field required", type: "missing", input: "secret@example.com" },
        { loc: "not-a-list", msg: "Odd" },
        { msg: 42 },
        "junk",
      ],
    });
    const error = apiErrorFromBody(422, noHeaders, body);
    expect(error.errorCode).toBe("HTTP_422");
    expect(error.details).toEqual({
      errors: [
        { loc: ["body", "email"], msg: "Field required", type: "missing" },
        { loc: [], msg: "Odd", type: "" },
      ],
    });
    expect(JSON.stringify(error.details)).not.toContain("secret");
  });

  it("treats a string legacy detail as a generic error", () => {
    const error = apiErrorFromBody(400, noHeaders, JSON.stringify({ detail: "internal detail" }));
    expect(error.message).toBe("Request failed (HTTP 400).");
    expect(error.details).toEqual({});
  });

  it("handles empty and non-JSON bodies", () => {
    expect(apiErrorFromBody(500, noHeaders, "").errorCode).toBe("HTTP_500");
    expect(apiErrorFromBody(500, noHeaders, "{not json").errorCode).toBe("HTTP_500");
  });
});

describe("apiErrorFromResponse", () => {
  it("survives unreadable bodies", async () => {
    const response = new Response("x", { status: 500 });
    await response.text();
    const error = await apiErrorFromResponse(response);
    expect(error.errorCode).toBe("HTTP_500");
  });
});

describe("parseRetryAfter", () => {
  it("parses seconds and HTTP dates", () => {
    const now = Date.parse("2026-01-01T00:00:00Z");
    expect(parseRetryAfter("120", now)).toBe(120);
    expect(parseRetryAfter("Thu, 01 Jan 2026 00:00:30 GMT", now)).toBe(30);
    expect(parseRetryAfter("Wed, 31 Dec 2025 00:00:00 GMT", now)).toBe(0);
  });

  it.each([null, "", "   ", "soon", "-5", "+5", "1.5", "5 seconds", "Thu"])("returns null for %j", (value) => {
    expect(parseRetryAfter(value)).toBeNull();
  });
});
