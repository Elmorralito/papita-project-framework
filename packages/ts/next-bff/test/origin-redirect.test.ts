import { describe, expect, it } from "vitest";

import { checkTrustedSameOrigin, isTrustedSameOrigin, normalizeOrigins, safeRedirectPath } from "../src/index.js";
import { APP_ORIGIN } from "./helpers.js";

function request(method: string, headers: Record<string, string>): Request {
  return new Request(`${APP_ORIGIN}/api/proxy/items`, { method, headers });
}

describe("isTrustedSameOrigin", () => {
  const trustedOrigins = ["https://www.example.com"];

  it.each<[string, string, Record<string, string>, boolean]>([
    // 1. Sec-Fetch-Site
    ["same-origin wins", "POST", { "sec-fetch-site": "same-origin", origin: "https://evil.example.com" }, true],
    ["same-origin is case-insensitive", "POST", { "sec-fetch-site": " SAME-ORIGIN " }, true],
    ["cross-site with untrusted Origin", "POST", { "sec-fetch-site": "cross-site", origin: "https://evil.example.com" }, false],
    ["cross-site with own Origin", "POST", { "sec-fetch-site": "cross-site", origin: APP_ORIGIN }, false],
    ["cross-site with trusted Origin", "POST", { "sec-fetch-site": "cross-site", origin: "https://www.example.com" }, true],
    ["same-site with trusted Origin", "POST", { "sec-fetch-site": "same-site", origin: "https://www.example.com" }, true],
    ["same-site without Origin", "POST", { "sec-fetch-site": "same-site" }, false],
    ["cross-site GET is still untrusted", "GET", { "sec-fetch-site": "cross-site" }, false],
    // 2. Origin
    ["none + own Origin", "POST", { "sec-fetch-site": "none", origin: APP_ORIGIN }, true],
    ["unknown Sec-Fetch-Site falls back to Origin", "POST", { "sec-fetch-site": "weird", origin: APP_ORIGIN }, true],
    ["own Origin", "POST", { origin: APP_ORIGIN }, true],
    ["trusted Origin", "POST", { origin: "https://www.example.com" }, true],
    ["Origin on another port", "POST", { origin: "https://app.example.com:8443" }, false],
    ["Origin on another scheme", "POST", { origin: "http://app.example.com" }, false],
    ["Origin on a sibling host", "POST", { origin: "https://evil.app.example.com" }, false],
    ["null Origin", "POST", { origin: "null" }, false],
    ["non-http Origin", "POST", { origin: "file://" }, false],
    ["Origin takes precedence over Referer", "POST", { origin: "https://evil.example.com", referer: `${APP_ORIGIN}/x` }, false],
    // 3. Referer
    ["own Referer", "POST", { referer: `${APP_ORIGIN}/page?q=1` }, true],
    ["foreign Referer", "POST", { referer: "https://evil.example.com/page" }, false],
    ["malformed Referer", "POST", { referer: "not a url" }, false],
    // 4. No signal
    ["no signal on POST", "POST", {}, false],
    ["no signal on PUT", "PUT", {}, false],
    ["no signal on PATCH", "PATCH", {}, false],
    ["no signal on DELETE", "DELETE", {}, false],
    ["none without Origin on POST", "POST", { "sec-fetch-site": "none" }, false],
    ["no signal on GET", "GET", {}, true],
    ["no signal on HEAD", "HEAD", {}, true],
  ])("%s", (_label, method, headers, expected) => {
    expect(isTrustedSameOrigin(request(method, headers), { trustedOrigins })).toBe(expected);
  });

  it("works without options", () => {
    expect(isTrustedSameOrigin(request("POST", { origin: APP_ORIGIN }))).toBe(true);
    expect(isTrustedSameOrigin(request("POST", { origin: "https://www.example.com" }))).toBe(false);
  });

  it("checkTrustedSameOrigin takes pre-normalized origins", () => {
    const trusted = normalizeOrigins(["https://www.example.com/"]);
    expect([...trusted]).toEqual(["https://www.example.com"]);
    expect(checkTrustedSameOrigin(request("POST", { origin: "https://www.example.com" }), trusted)).toBe(true);
  });

  it.each<[string, string]>([
    ["https://www.example.com", "https://www.example.com"],
    ["HTTPS://WWW.Example.com:443/", "https://www.example.com"],
    ["https://www.example.com:8443", "https://www.example.com:8443"],
    ["http://localhost:3000", "http://localhost:3000"],
    ["http://127.0.0.1:3000/", "http://127.0.0.1:3000"],
    ["http://[::1]:3000", "http://[::1]:3000"],
  ])("normalizeOrigins accepts %j", (raw, expected) => {
    expect([...normalizeOrigins([raw])]).toEqual([expected]);
  });

  it.each([
    "",
    "null",
    "not a url",
    "javascript:alert(1)",
    "ftp://files.example.com",
    "https://www.example.com/some/path",
    "https://www.example.com/?x=1",
    "https://www.example.com?",
    "https://www.example.com/#x",
    "https://www.example.com#",
    "https://user:pw@www.example.com",
    "https://@www.example.com",
    "http://www.example.com",
    "http://192.0.2.10",
    "http://localhost.example.com",
  ])("normalizeOrigins rejects %j", (origin) => {
    expect(() => normalizeOrigins([origin])).toThrow(TypeError);
  });
});

describe("safeRedirectPath", () => {
  it.each<[string, string]>([
    ["/", "/"],
    ["/dashboard", "/dashboard"],
    ["/a/b?x=1&x=2#h", "/a/b?x=1&x=2#h"],
    ["/search?q=%2F%2Fevil.example.com", "/search?q=%2F%2Fevil.example.com"],
    ["/caf%C3%A9", "/caf%C3%A9"],
    ["/a%20b", "/a%20b"],
    ["/apiary", "/apiary"],
    ["/docs/api", "/docs/api"],
    ["/javascript:alert(1)", "/javascript:alert(1)"],
    ["/a/./b", "/a/b"],
    ["/a/../b", "/b"],
    ["/x#//evil.example.com", "/x#//evil.example.com"],
  ])("accepts %j -> %j", (input, expected) => {
    expect(safeRedirectPath(input)).toBe(expected);
  });

  it.each<[string, unknown]>([
    ["empty", ""],
    ["null", null],
    ["undefined", undefined],
    ["number", 42],
    ["object", { toString: () => "/x" }],
    ["relative without slash", "dashboard"],
    ["protocol-relative", "//evil.example.com"],
    ["triple slash", "///evil.example.com"],
    ["slash-backslash", "/\\evil.example.com"],
    ["double backslash", "\\\\evil.example.com"],
    ["inner backslash", "/a\\b"],
    ["absolute https", "https://evil.example.com"],
    ["absolute http", "http://evil.example.com/x"],
    ["javascript scheme", "javascript:alert(1)"],
    ["data scheme", "data:text/html,x"],
    ["leading space", " /x"],
    ["raw tab", "/\t/evil.example.com"],
    ["raw newline", "/x\n"],
    ["raw CR", "/x\rSet-Cookie:a=b"],
    ["raw NUL", "/x\u0000"],
    ["raw DEL", "/x\u007f"],
    ["raw C1", "/x\u0085"],
    ["raw line separator", "/x\u2028"],
    ["raw space", "/a b"],
    ["encoded double slash", "/%2F%2Fevil.example.com"],
    ["encoded double slash lowercase", "/%2f%2fevil.example.com"],
    ["encoded slash after slash", "/%2f/evil.example.com"],
    ["encoded backslash", "/%5Cevil.example.com"],
    ["encoded backslash lowercase", "/%5c%5cevil.example.com"],
    ["double-encoded slashes", "/%252F%252Fevil.example.com"],
    ["triple-encoded backslash", "/%25255Cevil.example.com"],
    ["encoded CRLF", "/%0d%0aSet-Cookie:a=b"],
    ["encoded NUL", "/%00"],
    ["encoded line separator", "/%E2%80%A8"],
    ["malformed percent", "/%zz"],
    ["api root", "/api"],
    ["api subpath", "/api/proxy/items"],
    ["api trailing slash", "/api/"],
    ["api uppercase", "/API/x"],
    ["api with query", "/api?x=1"],
    ["encoded api", "/%61pi/x"],
    ["dot-dot into api", "/x/../api/items"],
    ["encoded dot-dot into api", "/%2e%2e/api"],
    ["mixed encoded dot-dot into api", "/x/.%2e/api"],
    ["too long", `/${"a".repeat(2048)}`],
  ])("rejects %s", (_label, input) => {
    expect(safeRedirectPath(input)).toBe("/");
  });

  it("returns the configured fallback", () => {
    expect(safeRedirectPath("//evil.example.com", { fallback: "/home" })).toBe("/home");
    expect(safeRedirectPath(undefined, { fallback: "" })).toBe("");
  });

  it("honours custom disallowPrefixes", () => {
    const opts = { disallowPrefixes: ["/admin/", "/_next"] };
    expect(safeRedirectPath("/api/x", opts)).toBe("/api/x");
    expect(safeRedirectPath("/admin", opts)).toBe("/");
    expect(safeRedirectPath("/Admin/users", opts)).toBe("/");
    expect(safeRedirectPath("/_next/static/x.js", opts)).toBe("/");
    expect(safeRedirectPath("/administrator", opts)).toBe("/administrator");
    expect(safeRedirectPath("/x", { disallowPrefixes: [] })).toBe("/x");
  });
});
