/**
 * Pure policy rules for the browser-to-CLI bridge (ADR-0014). Nothing here touches the
 * filesystem, the network or child processes, so every rule is unit-testable.
 */

/** Hard limits. Changing one is a security decision, not a tuning knob. */
export const LIMITS = Object.freeze({
  /** UTF-8 bytes of prompt accepted from the browser. */
  promptBytes: 16 * 1024,
  /** Bytes of CLI stdout returned to the browser before the child is killed. */
  outputBytes: 64 * 1024,
  /** Wall-clock budget for one CLI run. */
  timeoutMs: 90_000,
  /** Largest inbound Native Messaging frame. Must fit an escaped 16 KiB prompt plus the envelope. */
  inboundFrameBytes: 128 * 1024,
  /** Runs allowed per origin inside one window. */
  rateLimit: 10,
  rateWindowMs: 60_000,
  /** Default consent lifetime after the user grants an origin. */
  consentTtlMs: 8 * 60 * 60 * 1000,
});

/** Model names are passed to a CLI flag, so only a conservative character set is accepted. */
export const MODEL_PATTERN = /^[A-Za-z0-9._:-]{1,64}$/;

/** Request ids are echoed back and used for correlation, so keep them short and plain. */
export const REQUEST_ID_PATTERN = /^[A-Za-z0-9_-]{1,64}$/;

/** Environment variable names that may be forwarded from config. Loader and shell hooks never qualify. */
const EXTRA_ENV_NAME_PATTERN = /^[A-Z][A-Z0-9_]{0,63}$/;
const DENIED_ENV_NAMES = new Set(["PATH", "HOME", "NODE_OPTIONS", "BASH_ENV", "ENV", "IFS"]);
const DENIED_ENV_PREFIXES = ["LD_", "DYLD_", "npm_", "NPM_"];

/** Variables every child receives. Everything else is dropped. */
export const BASE_ENV_NAMES = Object.freeze(["PATH", "HOME", "LANG", "TERM"] as const);

export interface CliDefinition {
  /** Executable name, resolved through the allowlisted `PATH`. */
  readonly binary: string;
  /** Builds argv. The prompt always follows `--`, so it can never be read as a flag. */
  readonly buildArgs: (input: { readonly model: string | undefined; readonly prompt: string }) => readonly string[];
  /** Config variables this CLI needs by default. Secrets such as API keys are never included here. */
  readonly defaultEnv: readonly string[];
}

/**
 * Fixed CLI table. All entries run in print-only / non-editing mode, and the prompt follows `--`.
 * Only `claude` disables all built-in tools (`--tools ""`) and external MCP servers
 * (`--strict-mcp-config`). `codex` (`--sandbox read-only`) and `cursor` (`--mode=ask`) can still
 * read local files and user config, so both are disabled unless explicitly opted in via
 * `enabledClis`. Add an entry only after verifying its flags against the installed CLI's `--help`.
 */
export const CLI_TABLE = Object.freeze({
  claude: {
    binary: "claude",
    buildArgs: ({ model, prompt }) => [
      "-p",
      "--tools",
      "",
      "--strict-mcp-config",
      "--output-format",
      "text",
      "--no-session-persistence",
      ...(model === undefined ? [] : [`--model=${model}`]),
      "--",
      prompt,
    ],
    defaultEnv: ["CLAUDE_CONFIG_DIR"],
  },
  codex: {
    binary: "codex",
    buildArgs: ({ model, prompt }) => [
      "--ask-for-approval",
      "never",
      "exec",
      "--sandbox",
      "read-only",
      "--ephemeral",
      "--skip-git-repo-check",
      ...(model === undefined ? [] : [`--model=${model}`]),
      "--",
      prompt,
    ],
    defaultEnv: ["CODEX_HOME"],
  },
  cursor: {
    binary: "cursor",
    buildArgs: ({ model, prompt }) => [
      "agent",
      "-p",
      "--mode=ask",
      "--sandbox",
      "enabled",
      "--output-format",
      "text",
      ...(model === undefined ? [] : [`--model=${model}`]),
      "--",
      prompt,
    ],
    defaultEnv: ["CURSOR_CONFIG_DIR"],
  },
} satisfies Record<string, CliDefinition>);

export type CliName = keyof typeof CLI_TABLE;

export const CLI_NAMES: readonly CliName[] = Object.freeze(Object.keys(CLI_TABLE) as CliName[]);
export const DEFAULT_ENABLED_CLIS: readonly CliName[] = Object.freeze(["claude"] as const);

export function isCliName(value: unknown): value is CliName {
  return typeof value === "string" && Object.prototype.hasOwnProperty.call(CLI_TABLE, value);
}

/**
 * Returns the origin in canonical `scheme://host[:port]` form, or `null` when the value is not
 * exactly that. Paths, queries, fragments, credentials, default-port spellings and trailing
 * slashes are rejected so the allowlist can only match one spelling per origin.
 */
export function normalizeOrigin(value: unknown): string | null {
  // Wildcards are never part of an origin here; the allowlist matches exact strings only.
  if (typeof value !== "string" || value.length > 2048 || value.includes("*")) return null;
  let url: URL;
  try {
    url = new URL(value);
  } catch {
    return null;
  }
  if (url.protocol !== "https:" && url.protocol !== "http:") return null;
  if (url.username !== "" || url.password !== "") return null;
  if (url.pathname !== "/" || url.search !== "" || url.hash !== "") return null;
  return url.origin === value ? value : null;
}

/** Builds the origin allowlist. Throws on any entry that is not a canonical origin. */
export function parseOriginAllowlist(entries: readonly unknown[]): ReadonlySet<string> {
  const allowed = new Set<string>();
  for (const entry of entries) {
    const origin = normalizeOrigin(entry);
    if (origin === null) {
      throw new TypeError("allowedOrigins entries must be exact scheme://host[:port] origins");
    }
    allowed.add(origin);
  }
  return allowed;
}

export function isExtraEnvName(name: unknown): name is string {
  return (
    typeof name === "string" &&
    EXTRA_ENV_NAME_PATTERN.test(name) &&
    !DENIED_ENV_NAMES.has(name) &&
    !DENIED_ENV_PREFIXES.some((prefix) => name.startsWith(prefix))
  );
}

/**
 * Builds the child environment from the allowlist only: the base names, the CLI's own config
 * names, and any extra names the operator configured. Values come from `parent`, never from the browser.
 */
export function buildChildEnv(
  parent: Readonly<Record<string, string | undefined>>,
  cli: CliDefinition,
  extraNames: readonly string[] = [],
): Record<string, string> {
  const names = [...BASE_ENV_NAMES, ...cli.defaultEnv, ...extraNames.filter(isExtraEnvName)];
  const env: Record<string, string> = {};
  for (const name of new Set(names)) {
    const value = parent[name];
    if (value !== undefined) env[name] = value;
  }
  return env;
}

export interface RunRequest {
  readonly requestId: string;
  readonly origin: string;
  readonly cli: CliName;
  readonly model: string | undefined;
  readonly prompt: string;
}

export type RequestValidation = { readonly ok: true; readonly request: RunRequest } | { readonly ok: false };

export interface HealthRequest {
  readonly action: "health";
  readonly requestId: string | undefined;
}

export type HealthValidation =
  | { readonly ok: true; readonly request: HealthRequest }
  | { readonly ok: false };

/** Validates an optional `health` probe envelope used by the extension popup and page status check. */
export function validateHealthRequest(message: unknown): HealthValidation {
  if (!isRecord(message) || message["action"] !== "health") return { ok: false };
  const requestId = message["requestId"];
  if (requestId !== undefined && (typeof requestId !== "string" || !REQUEST_ID_PATTERN.test(requestId))) {
    return { ok: false };
  }
  return {
    ok: true,
    request: {
      action: "health",
      requestId: requestId === undefined ? undefined : requestId,
    },
  };
}

/**
 * Validates a `run` envelope from the extension. The origin field is what the extension reported;
 * the host still checks it against the allowlist, and the extension must derive it from
 * `sender.origin` (see ADR-0014).
 */
export function validateRunRequest(message: unknown): RequestValidation {
  if (!isRecord(message)) return { ok: false };
  const { action, requestId, origin, cli, model, prompt } = message;
  if (action !== undefined && action !== "run") return { ok: false };
  if (typeof requestId !== "string" || !REQUEST_ID_PATTERN.test(requestId)) return { ok: false };
  if (normalizeOrigin(origin) === null) return { ok: false };
  if (!isCliName(cli)) return { ok: false };
  if (model !== undefined && (typeof model !== "string" || !MODEL_PATTERN.test(model))) return { ok: false };
  if (!isValidPrompt(prompt)) return { ok: false };
  return {
    ok: true,
    request: {
      requestId,
      origin: origin as string,
      cli,
      model: model === undefined ? undefined : (model as string),
      prompt,
    },
  };
}

export function isValidPrompt(prompt: unknown): prompt is string {
  if (typeof prompt !== "string" || prompt.trim() === "") return false;
  if (prompt.includes("\u0000")) return false;
  return new TextEncoder().encode(prompt).byteLength <= LIMITS.promptBytes;
}

export interface RateLimiter {
  /** Records one attempt for `key` and returns `false` when the key is over its limit. */
  take(key: string, now: number): boolean;
}

/** Sliding-window limiter per key (origin). Expired windows are pruned on every call. */
export function createRateLimiter(
  limit: number = LIMITS.rateLimit,
  windowMs: number = LIMITS.rateWindowMs,
): RateLimiter {
  const hits = new Map<string, number[]>();
  return {
    take(key, now) {
      for (const [otherKey, times] of hits) {
        const fresh = times.filter((time) => now - time < windowMs);
        if (fresh.length === 0) hits.delete(otherKey);
        else hits.set(otherKey, fresh);
      }
      const current = hits.get(key) ?? [];
      if (current.length >= limit) return false;
      current.push(now);
      hits.set(key, current);
      return true;
    },
  };
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}
