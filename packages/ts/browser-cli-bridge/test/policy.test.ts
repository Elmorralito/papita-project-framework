import { describe, expect, it } from "vitest";

import {
  BASE_ENV_NAMES,
  CLI_NAMES,
  CLI_TABLE,
  LIMITS,
  buildChildEnv,
  createRateLimiter,
  isExtraEnvName,
  isValidPrompt,
  normalizeOrigin,
  parseOriginAllowlist,
  validateHealthRequest,
  validateRunRequest,
} from "../src/policy.js";

const VALID = {
  requestId: "req-1",
  origin: "https://app.example.com",
  cli: "claude",
  prompt: "summarise this",
};

describe("normalizeOrigin", () => {
  it.each(["https://app.example.com", "http://localhost:5173", "https://example.com:8443"])(
    "accepts the canonical origin %s",
    (origin) => {
      expect(normalizeOrigin(origin)).toBe(origin);
    },
  );

  it.each([
    ["trailing slash", "https://app.example.com/"],
    ["default port spelled out", "https://app.example.com:443"],
    ["uppercase host", "https://App.example.com"],
    ["path", "https://app.example.com/x"],
    ["query", "https://app.example.com?q=1"],
    ["fragment", "https://app.example.com#f"],
    ["credentials", "https://user:pw@app.example.com"],
    ["other scheme", "javascript:alert(1)"],
    ["ftp scheme", "ftp://app.example.com"],
    ["chrome-extension scheme", "chrome-extension://abcdefghijklmnopabcdefghijklmnop"],
    ["the literal null origin", "null"],
    ["empty string", ""],
    ["non-string", 42],
    ["wildcard host", "https://*.example.com"],
  ])("rejects %s", (_label, value) => {
    expect(normalizeOrigin(value)).toBeNull();
  });

  it("rejects over-long input before parsing it", () => {
    expect(normalizeOrigin(`https://${"a".repeat(3000)}.example.com`)).toBeNull();
  });
});

describe("parseOriginAllowlist", () => {
  it("returns a set of canonical origins", () => {
    expect([...parseOriginAllowlist(["https://a.example.com", "http://localhost:3000"])]).toEqual([
      "https://a.example.com",
      "http://localhost:3000",
    ]);
  });

  it("throws if any entry is not an exact origin", () => {
    expect(() => parseOriginAllowlist(["https://a.example.com", "https://b.example.com/"])).toThrow(TypeError);
  });
});

describe("validateRunRequest", () => {
  it("accepts a minimal valid envelope", () => {
    const result = validateRunRequest(VALID);
    expect(result).toEqual({ ok: true, request: { ...VALID, model: undefined } });
  });

  it("accepts an explicit run action", () => {
    const result = validateRunRequest({ action: "run", ...VALID });
    expect(result).toEqual({ ok: true, request: { ...VALID, model: undefined } });
  });

  it("rejects unknown actions on run requests", () => {
    expect(validateRunRequest({ action: "health", ...VALID }).ok).toBe(false);
    expect(validateRunRequest({ action: "exec", ...VALID }).ok).toBe(false);
  });

  it("accepts a model name in the allowed pattern", () => {
    const result = validateRunRequest({ ...VALID, model: "claude-sonnet-4.6:latest" });
    expect(result.ok && result.request.model).toBe("claude-sonnet-4.6:latest");
  });

  it.each([
    ["missing request id", { ...VALID, requestId: undefined }],
    ["request id with spaces", { ...VALID, requestId: "a b" }],
    ["request id over 64 chars", { ...VALID, requestId: "x".repeat(65) }],
    ["non-canonical origin", { ...VALID, origin: "https://app.example.com/" }],
    ["unknown cli", { ...VALID, cli: "rm" }],
    ["inherited property name as cli", { ...VALID, cli: "__proto__" }],
    ["constructor as cli", { ...VALID, cli: "constructor" }],
    ["model with a space", { ...VALID, model: "a b" }],
    ["model over 64 chars", { ...VALID, model: "m".repeat(65) }],
    ["non-string model", { ...VALID, model: 7 }],
    ["empty prompt", { ...VALID, prompt: "   " }],
    ["prompt with a NUL byte", { ...VALID, prompt: "a\u0000b" }],
    ["prompt not a string", { ...VALID, prompt: ["x"] }],
    ["array envelope", [VALID]],
    ["null envelope", null],
  ])("rejects %s", (_label, message) => {
    expect(validateRunRequest(message).ok).toBe(false);
  });
});

describe("isValidPrompt", () => {
  it("counts the byte limit in UTF-8, not characters", () => {
    const fitsBytes = "a".repeat(LIMITS.promptBytes);
    const overBytes = "é".repeat(LIMITS.promptBytes / 2 + 1);
    expect(isValidPrompt(fitsBytes)).toBe(true);
    expect(overBytes.length).toBeLessThan(LIMITS.promptBytes);
    expect(isValidPrompt(overBytes)).toBe(false);
  });
});

describe("CLI_TABLE claude entry", () => {
  const claude = CLI_TABLE.claude;

  it("runs non-agentic: print mode, no tools, strict MCP isolation, no session persistence", () => {
    const args = claude.buildArgs({ model: undefined, prompt: "hi" });
    expect(args).toEqual([
      "-p",
      "--tools",
      "",
      "--strict-mcp-config",
      "--output-format",
      "text",
      "--no-session-persistence",
      "--",
      "hi",
    ]);
  });

  it("places the prompt after -- so a prompt that looks like a flag stays positional", () => {
    const args = claude.buildArgs({ model: undefined, prompt: "--tools default" });
    expect(args.at(-1)).toBe("--tools default");
    expect(args.indexOf("--")).toBe(args.length - 2);
  });

  it("passes the model as --model=<value> so a value cannot start a new flag", () => {
    const args = claude.buildArgs({ model: "sonnet", prompt: "hi" });
    expect(args).toContain("--model=sonnet");
    expect(args).not.toContain("--model");
  });

  it("keeps a model that starts with a dash inside the --model= value", () => {
    // The ADR pattern allows a leading dash. In `--model=<value>` form it stays a value, not a flag.
    const args = claude.buildArgs({ model: "--dangerous", prompt: "hi" });
    expect(args).toContain("--model=--dangerous");
    expect(args).not.toContain("--dangerous");
  });

  it("keeps the API key out of the default environment", () => {
    expect(claude.defaultEnv).not.toContain("ANTHROPIC_API_KEY");
  });
});

describe("CLI_TABLE codex and cursor entries", () => {
  it("lists claude, codex, and cursor in CLI_NAMES", () => {
    expect(CLI_NAMES).toEqual(["claude", "codex", "cursor"]);
  });

  it("runs codex in read-only ephemeral non-interactive mode with -- before prompt", () => {
    const args = CLI_TABLE.codex.buildArgs({ model: "gpt-5", prompt: "--dangerously-bypass-approvals-and-sandbox" });
    expect(args).toEqual([
      "--ask-for-approval",
      "never",
      "exec",
      "--sandbox",
      "read-only",
      "--ephemeral",
      "--skip-git-repo-check",
      "--model=gpt-5",
      "--",
      "--dangerously-bypass-approvals-and-sandbox",
    ]);
    expect(CLI_TABLE.codex.defaultEnv).toEqual(["CODEX_HOME"]);
  });

  it("runs cursor agent in ask mode with sandbox enabled and -- before prompt", () => {
    const args = CLI_TABLE.cursor.buildArgs({ model: "sonnet-4", prompt: "--force" });
    expect(args).toEqual([
      "agent",
      "-p",
      "--mode=ask",
      "--sandbox",
      "enabled",
      "--output-format",
      "text",
      "--model=sonnet-4",
      "--",
      "--force",
    ]);
    expect(CLI_TABLE.cursor.defaultEnv).toEqual(["CURSOR_CONFIG_DIR"]);
  });
});

describe("validateHealthRequest", () => {
  it("accepts health probes with optional valid requestId", () => {
    expect(validateHealthRequest({ action: "health" })).toEqual({
      ok: true,
      request: { action: "health", requestId: undefined },
    });
    expect(validateHealthRequest({ action: "health", requestId: "h-1" })).toEqual({
      ok: true,
      request: { action: "health", requestId: "h-1" },
    });
    expect(validateHealthRequest({ action: "health", requestId: "bad id" }).ok).toBe(false);
    expect(validateHealthRequest({ action: "run" }).ok).toBe(false);
  });
});

describe("buildChildEnv", () => {
  const parent = {
    PATH: "/usr/bin",
    HOME: "/srv/papita-test",
    LANG: "en_US.UTF-8",
    TERM: "xterm",
    CLAUDE_CONFIG_DIR: "/srv/papita-test/.claude",
    ANTHROPIC_API_KEY: "test-placeholder-value",
    AWS_SECRET_ACCESS_KEY: "test-placeholder-value",
    NODE_OPTIONS: "--require /tmp/evil.js",
  };

  it("forwards only the base names and the CLI's own config names", () => {
    const env = buildChildEnv(parent, CLI_TABLE.claude);
    expect(Object.keys(env).sort()).toEqual([...BASE_ENV_NAMES, "CLAUDE_CONFIG_DIR"].sort());
    expect(env).not.toHaveProperty("AWS_SECRET_ACCESS_KEY");
  });

  it("adds operator-configured extra names only when they pass the name rules", () => {
    const env = buildChildEnv(parent, CLI_TABLE.claude, ["ANTHROPIC_API_KEY", "NODE_OPTIONS", "LD_PRELOAD", "bad"]);
    expect(env["ANTHROPIC_API_KEY"]).toBe("test-placeholder-value");
    expect(env).not.toHaveProperty("NODE_OPTIONS");
    expect(env).not.toHaveProperty("LD_PRELOAD");
    expect(env).not.toHaveProperty("bad");
  });
});

describe("isExtraEnvName", () => {
  it.each(["PATH", "HOME", "NODE_OPTIONS", "BASH_ENV", "LD_PRELOAD", "DYLD_INSERT_LIBRARIES", "lowercase", "1BAD"])(
    "rejects %s",
    (name) => {
      expect(isExtraEnvName(name)).toBe(false);
    },
  );

  it("accepts ordinary config variable names", () => {
    expect(isExtraEnvName("ANTHROPIC_API_KEY")).toBe(true);
  });
});

describe("createRateLimiter", () => {
  it("allows the limit per key inside a window, then refuses", () => {
    const limiter = createRateLimiter(2, 1000);
    expect(limiter.take("https://a.example.com", 0)).toBe(true);
    expect(limiter.take("https://a.example.com", 10)).toBe(true);
    expect(limiter.take("https://a.example.com", 20)).toBe(false);
  });

  it("counts keys separately", () => {
    const limiter = createRateLimiter(1, 1000);
    expect(limiter.take("https://a.example.com", 0)).toBe(true);
    expect(limiter.take("https://b.example.com", 0)).toBe(true);
  });

  it("frees capacity once the window has passed", () => {
    const limiter = createRateLimiter(1, 1000);
    expect(limiter.take("https://a.example.com", 0)).toBe(true);
    expect(limiter.take("https://a.example.com", 500)).toBe(false);
    expect(limiter.take("https://a.example.com", 1000)).toBe(true);
  });
});
