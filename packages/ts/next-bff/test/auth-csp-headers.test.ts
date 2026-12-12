import { afterEach, describe, expect, it, vi } from "vitest";

import {
  NONCE_HEADER,
  assertCspSources,
  buildCsp,
  createAuthProxy,
  decideAuth,
  generateNonce,
  isApiPath,
  isPublicPath,
  prepareCspRequest,
  securityHeaders,
  type AuthContinueContext,
  type DecideAuthInput,
} from "../src/index.js";
import { APP_ORIGIN, SESSION_COOKIE, envelope, randomSecret } from "./helpers.js";

afterEach(() => {
  vi.unstubAllEnvs();
});

function directives(policy: string): Map<string, string[]> {
  return new Map(
    policy.split(";").map((d) => {
      const [name, ...values] = d.trim().split(/\s+/);
      return [name as string, values];
    }),
  );
}

describe("buildCsp", () => {
  it("builds a strict nonce policy", () => {
    const nonce = generateNonce();
    expect(buildCsp(nonce)).toBe(
      [
        "default-src 'self'",
        `script-src 'self' 'nonce-${nonce}' 'strict-dynamic'`,
        `style-src 'self' 'nonce-${nonce}'`,
        "object-src 'none'",
        "base-uri 'none'",
        "frame-ancestors 'none'",
        "form-action 'self'",
        "img-src 'self' data: blob:",
        "font-src 'self'",
        "connect-src 'self'",
        "upgrade-insecure-requests",
      ].join("; "),
    );
  });

  it.each(["production", "test", undefined])("never allows unsafe script sources when NODE_ENV=%s", (nodeEnv) => {
    vi.stubEnv("NODE_ENV", nodeEnv);
    const policy = buildCsp(generateNonce(), { developmentEval: true, allowInlineStyleAttributes: true });
    const script = directives(policy).get("script-src") ?? [];
    expect(script).not.toContain("'unsafe-inline'");
    expect(script).not.toContain("'unsafe-eval'");
    expect(policy).not.toMatch(/script-src[^;]*unsafe/);
  });

  it("adds 'unsafe-eval' only for the development server, never 'unsafe-inline'", () => {
    vi.stubEnv("NODE_ENV", "development");
    const script = directives(buildCsp(generateNonce(), { developmentEval: true })).get("script-src") ?? [];
    expect(script).toContain("'unsafe-eval'");
    expect(script).not.toContain("'unsafe-inline'");
    expect(directives(buildCsp(generateNonce())).get("script-src")).not.toContain("'unsafe-eval'");
  });

  it("appends validated extra sources", () => {
    const policy = directives(
      buildCsp(generateNonce(), {
        extraConnectSrc: ["https://telemetry.example.com", "wss://app.example.com"],
        extraImgSrc: ["https://*.cdn.example.com"],
        extraFontSrc: ["https://fonts.example.com/static/"],
        extraStyleSrc: ["https://styles.example.com"],
        allowInlineStyleAttributes: true,
        upgradeInsecureRequests: false,
        reportTo: "csp-endpoint",
      }),
    );
    expect(policy.get("connect-src")).toEqual(["'self'", "https://telemetry.example.com", "wss://app.example.com"]);
    expect(policy.get("img-src")).toEqual(["'self'", "data:", "blob:", "https://*.cdn.example.com"]);
    expect(policy.get("font-src")).toEqual(["'self'", "https://fonts.example.com/static/"]);
    expect(policy.get("style-src")?.at(-1)).toBe("https://styles.example.com");
    expect(policy.get("style-src-attr")).toEqual(["'unsafe-inline'"]);
    expect(policy.get("report-to")).toEqual(["csp-endpoint"]);
    expect(policy.has("upgrade-insecure-requests")).toBe(false);
  });

  it.each([
    "'unsafe-inline'",
    "'unsafe-eval'",
    "'self'",
    "*",
    "http:",
    "http://*",
    "javascript:",
    "https://a.example.com; script-src *",
    "https://a.example.com 'unsafe-inline'",
    "ftp://files.example.com",
    "",
  ])("rejects extra source %j", (source) => {
    expect(() => assertCspSources([source], "connect-src")).toThrow(TypeError);
    expect(() => buildCsp(generateNonce(), { extraConnectSrc: [source] })).toThrow(TypeError);
  });

  it("accepts scheme sources that cannot widen script execution", () => {
    expect(assertCspSources(["https:", "wss:", "data:", "blob:"], "img-src")).toHaveLength(4);
  });

  it.each(["", "short", "has space in it here", "abc'def0123456789", "abcdefghijklmnop;q"])("rejects nonce %j", (nonce) => {
    expect(() => buildCsp(nonce)).toThrow(TypeError);
  });

  it("rejects an invalid report group", () => {
    expect(() => buildCsp(generateNonce(), { reportTo: "a b" })).toThrow(TypeError);
  });

  it("generateNonce yields unique 128-bit base64url values", () => {
    const nonces = new Set(Array.from({ length: 100 }, generateNonce));
    expect(nonces.size).toBe(100);
    for (const nonce of nonces) expect(nonce).toMatch(/^[A-Za-z0-9_-]{22}$/);
  });
});

describe("decideAuth", () => {
  const base: Omit<DecideAuthInput, "pathname"> = {
    search: "",
    hasSession: false,
    publicPaths: ["/about", "/api/auth/login", "/docs/"],
    loginPath: "/login",
  };
  const decide = (pathname: string, extra: Partial<DecideAuthInput> = {}) => decideAuth({ ...base, pathname, ...extra });

  it.each(["/login", "/login/callback", "/about", "/api/auth/login", "/docs", "/docs/x", "/_next/static/chunk.js", "/_next/image", "/favicon.ico"])(
    "lets public path %s through without a session",
    (pathname) => {
      expect(decide(pathname)).toEqual({ action: "continue" });
    },
  );

  it.each(["/", "/dashboard", "/api/items", "/aboutx", "/docsx"])("lets %s through with a session", (pathname) => {
    expect(decide(pathname, { hasSession: true })).toEqual({ action: "continue" });
  });

  it.each(["/api", "/api/", "/api/proxy/items", "/API/items", "/%61pi/items", "/api/auth/logout"])(
    "answers unauthorized for API path %s",
    (pathname) => {
      expect(decide(pathname)).toEqual({ action: "unauthorized" });
    },
  );

  it.each<[string, string, string]>([
    ["/", "", "/login"],
    ["/dashboard", "", "/login?next=%2Fdashboard"],
    ["/reports/1", "?tab=a&tab=b", "/login?next=%2Freports%2F1%3Ftab%3Da%26tab%3Db"],
    ["/apix", "", "/login?next=%2Fapix"],
    ["//evil.example.com", "", "/login"],
    ["/%2F%2Fevil.example.com", "", "/login"],
  ])("redirects page %s%s to %s", (pathname, search, location) => {
    expect(decide(pathname, { search })).toEqual({ action: "redirect", location });
  });

  it.each([
    "/login/..%2Fdashboard",
    "/about/%2e%2e/admin",
    "/about%2F..%2Fadmin",
    "/docs/..\\admin",
    "/about//admin",
    "/about/%zz",
  ])("does not treat traversal tricks like %s as public", (pathname) => {
    expect(isPublicPath(pathname, base.publicPaths, base.loginPath)).toBe(false);
    expect(decide(pathname).action).toBe("redirect");
  });

  it("supports a custom apiPrefix and a root-only public path", () => {
    expect(isApiPath("/rpc/x", "/rpc")).toBe(true);
    expect(isApiPath("/api/x", "/rpc")).toBe(false);
    expect(isApiPath("/%zz")).toBe(false);
    expect(decide("/rpc/x", { apiPrefix: "/rpc" })).toEqual({ action: "unauthorized" });
    expect(isPublicPath("/", ["/"], "/login")).toBe(true);
    expect(isPublicPath("/x", ["/"], "/login")).toBe(false);
  });
});

describe("createAuthProxy", () => {
  const options = { publicPaths: ["/about"], loginPath: "/login", sessionCookieName: SESSION_COOKIE };
  const page = (path: string, headers: Record<string, string> = {}) => new Request(`${APP_ORIGIN}${path}`, { headers });
  const withSession = { cookie: `${SESSION_COOKIE}=${randomSecret(8)}` };

  it.each(["login", "//login", "/login?x=1", "/login#x", "https://example.com/login", "/log\nin"])(
    "rejects loginPath %j",
    (loginPath) => {
      expect(() => createAuthProxy({ ...options, loginPath })).toThrow(TypeError);
    },
  );

  it("answers JSON 401 for API paths without a session", async () => {
    const proxy = createAuthProxy(options);
    const res = proxy(page("/api/items", { "x-correlation-id": "corr-0009" })) as Response;
    expect(res.status).toBe(401);
    expect(res.headers.get("content-type")).toBe("application/json; charset=utf-8");
    expect(res.headers.get("cache-control")).toBe("no-store");
    expect(res.headers.get("content-security-policy")).toContain("'strict-dynamic'");
    expect(await envelope(res)).toEqual({
      error: { error_code: "UNAUTHORIZED", message: "Authentication required", details: null, correlation_id: "corr-0009" },
    });
  });

  it.each([
    "not a url",
    "ftp://www.example.com",
    "javascript:alert(1)",
    "",
    "null",
    "https://www.example.com/ignored/path",
    "https://www.example.com/?next=/x",
    "https://www.example.com/#x",
    "https://user:pw@www.example.com",
    "http://www.example.com",
  ])(
    "rejects publicOrigin %j at creation",
    (publicOrigin) => {
      expect(() => createAuthProxy({ ...options, publicOrigin })).toThrow(TypeError);
    },
  );

  it("redirects pages to loginPath?next=<safe path>", () => {
    const proxy = createAuthProxy(options);
    const res = proxy(page("/reports/7?range=30d")) as Response;
    expect(res.status).toBe(307);
    expect(res.headers.get("location")).toBe("/login?next=%2Freports%2F7%3Frange%3D30d");
    expect(res.headers.get("cache-control")).toBe("no-store");
    expect(res.headers.get("content-security-policy")).toMatch(/^default-src 'self'; script-src/);
  });

  it("uses an absolute Location when publicOrigin is set", () => {
    const proxy = createAuthProxy({ ...options, publicOrigin: "https://www.example.com/" });
    const res = proxy(page("/dashboard")) as Response;
    expect(res.headers.get("location")).toBe("https://www.example.com/login?next=%2Fdashboard");
    const local = createAuthProxy({ ...options, publicOrigin: "http://localhost:3000" });
    expect((local(page("/dashboard")) as Response).headers.get("location")).toBe(
      "http://localhost:3000/login?next=%2Fdashboard",
    );
  });

  it("hands a per-request nonce and CSP to next() and sets CSP on the response", () => {
    const proxy = createAuthProxy(options);
    const seen: AuthContinueContext[] = [];
    const next = (context: AuthContinueContext) => {
      seen.push(context);
      return new Response("ok");
    };
    const first = proxy(page("/dashboard", { ...withSession, [NONCE_HEADER]: "attacker-nonce" }), next) as Response;
    const second = proxy(page("/dashboard", withSession), next) as Response;

    const [a, b] = seen as [AuthContinueContext, AuthContinueContext];
    expect(a.nonce).not.toBe(b.nonce);
    expect(a.requestHeaders.get(NONCE_HEADER)).toBe(a.nonce);
    expect(a.requestHeaders.get("content-security-policy")).toBe(a.csp);
    expect(a.requestHeaders.get("cookie")).toBe(withSession.cookie);
    expect(a.csp).toContain(`'nonce-${a.nonce}'`);
    expect(first.headers.get("content-security-policy")).toBe(a.csp);
    expect(second.headers.get("content-security-policy")).toBe(b.csp);

    const script = directives(a.csp ?? "").get("script-src") ?? [];
    expect(script).toEqual(["'self'", `'nonce-${a.nonce}'`, "'strict-dynamic'"]);
    const policy = directives(a.csp ?? "");
    expect(policy.get("object-src")).toEqual(["'none'"]);
    expect(policy.get("base-uri")).toEqual(["'none'"]);
    expect(policy.get("frame-ancestors")).toEqual(["'none'"]);
  });

  it("returns undefined to continue when no next() is given", () => {
    const proxy = createAuthProxy(options);
    expect(proxy(page("/dashboard", withSession))).toBeUndefined();
    expect(proxy(page("/about"))).toBeUndefined();
  });

  it("copies immutable responses from next() before adding CSP", () => {
    const proxy = createAuthProxy(options);
    const res = proxy(page("/dashboard", withSession), () => Response.redirect(`${APP_ORIGIN}/elsewhere`, 302)) as Response;
    expect(res.status).toBe(302);
    expect(res.headers.get("location")).toBe(`${APP_ORIGIN}/elsewhere`);
    expect(res.headers.get("content-security-policy")).toContain("'strict-dynamic'");
  });

  it("can disable CSP entirely", () => {
    const proxy = createAuthProxy({ ...options, csp: false });
    let context: AuthContinueContext | undefined;
    const res = proxy(page("/dashboard", { ...withSession, [NONCE_HEADER]: "spoofed" }), (c) => {
      context = c;
      return new Response("ok");
    }) as Response;
    expect(context?.csp).toBeNull();
    expect(context?.requestHeaders.has(NONCE_HEADER)).toBe(false);
    expect(res.headers.has("content-security-policy")).toBe(false);
  });

  it("passes CSP options through and gates developmentEval on NODE_ENV", () => {
    const run = () => {
      const proxy = createAuthProxy({ ...options, csp: { developmentEval: true, extraConnectSrc: ["wss://app.example.com"] } });
      return (proxy(page("/dashboard", withSession), () => new Response("ok")) as Response).headers.get(
        "content-security-policy",
      ) as string;
    };
    vi.stubEnv("NODE_ENV", "production");
    expect(run()).not.toContain("'unsafe-eval'");
    expect(run()).toContain("connect-src 'self' wss://app.example.com");
    vi.stubEnv("NODE_ENV", "development");
    expect(run()).toContain("'unsafe-eval'");
  });

  it("falls back to the mode-dependent default cookie name", () => {
    const proxy = createAuthProxy({ publicPaths: [], loginPath: "/login" });
    expect(proxy(page("/dashboard", { cookie: `__Host-session=${randomSecret(8)}` }))).toBeUndefined();
    expect((proxy(page("/dashboard", { cookie: `session=${randomSecret(8)}` })) as Response).status).toBe(307);
  });

  it("prepareCspRequest works standalone", () => {
    const prepared = prepareCspRequest(page("/x", { [NONCE_HEADER]: "spoofed" }));
    expect(prepared.requestHeaders.get(NONCE_HEADER)).toBe(prepared.nonce);
    expect(prepared.csp).toContain(`'nonce-${prepared.nonce}'`);
  });
});

describe("securityHeaders", () => {
  const asMap = (entries: { key: string; value: string }[]) => new Map(entries.map((e) => [e.key, e.value]));

  it("returns hardened defaults", () => {
    const headers = asMap(securityHeaders());
    expect(headers.get("X-Content-Type-Options")).toBe("nosniff");
    expect(headers.get("Referrer-Policy")).toBe("strict-origin-when-cross-origin");
    expect(headers.get("X-Frame-Options")).toBe("DENY");
    expect(headers.get("Cross-Origin-Opener-Policy")).toBe("same-origin");
    expect(headers.get("Permissions-Policy")).toContain("camera=()");
    expect(headers.get("Strict-Transport-Security")).toBe("max-age=63072000; includeSubDomains");
    expect(headers.get("Content-Security-Policy")).toBe(
      "object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'; connect-src 'self'",
    );
    for (const value of headers.values()) expect(value).not.toMatch(/unsafe-(inline|eval)/);
  });

  it("toggles HSTS and preload", () => {
    expect(asMap(securityHeaders({ hsts: false })).has("Strict-Transport-Security")).toBe(false);
    expect(asMap(securityHeaders({ hstsPreload: true })).get("Strict-Transport-Security")).toBe(
      "max-age=63072000; includeSubDomains; preload",
    );
  });

  it("adds validated extraConnectSrc and can drop the baseline CSP", () => {
    const csp = asMap(securityHeaders({ extraConnectSrc: ["https://telemetry.example.com"] })).get("Content-Security-Policy");
    expect(csp).toMatch(/connect-src 'self' https:\/\/telemetry\.example\.com$/);
    expect(() => securityHeaders({ extraConnectSrc: ["*"] })).toThrow(TypeError);
    expect(asMap(securityHeaders({ baselineCsp: false })).has("Content-Security-Policy")).toBe(false);
  });
});
