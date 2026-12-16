/**
 * Message loop for the Native Messaging host. Each inbound frame is validated, checked against the
 * allowlist, consent and rate limit, then run. Frames are handled one at a time, so at most one
 * agentic CLI runs per host process.
 */

import {
  CLI_NAMES,
  CLI_TABLE,
  type CliName,
  LIMITS,
  buildChildEnv,
  isCliName,
  normalizeOrigin,
  type RateLimiter,
  type RunRequest,
  validateHealthRequest,
  validateRunRequest,
} from "./policy.js";
import { encodeFrame, FrameDecoder } from "./framing.js";
import { type BridgeConfig, grantConsent, hasActiveConsent, readConsents, revokeConsent } from "./store.js";
import { type RunOptions, type RunResult, isBinaryOnPath, runCli } from "./runner.js";

export type HostErrorCode =
  | "BAD_REQUEST"
  | "ORIGIN_NOT_ALLOWED"
  | "CLI_NOT_ENABLED"
  | "CONSENT_REQUIRED"
  | "RATE_LIMITED"
  | "CLI_NOT_FOUND"
  | "CLI_FAILED"
  | "TIMEOUT"
  | "OUTPUT_TOO_LARGE"
  | "FRAME_TOO_LARGE";

/** Fixed, generic messages. Nothing from the CLI, the filesystem or the request is echoed back. */
export const HOST_ERROR_MESSAGES: Readonly<Record<HostErrorCode, string>> = Object.freeze({
  BAD_REQUEST: "The request was not valid.",
  ORIGIN_NOT_ALLOWED: "This site is not allowed to use the bridge.",
  CLI_NOT_ENABLED: "This CLI is not enabled in the bridge configuration.",
  CONSENT_REQUIRED: "Consent is required or has expired for this site.",
  RATE_LIMITED: "Too many requests from this site. Try again shortly.",
  CLI_NOT_FOUND: "The requested CLI is not installed.",
  CLI_FAILED: "The CLI did not complete successfully.",
  TIMEOUT: "The CLI took too long and was stopped.",
  OUTPUT_TOO_LARGE: "The CLI output exceeded the size limit.",
  FRAME_TOO_LARGE: "The request was too large.",
});

export interface CliStatus {
  readonly cli: CliName;
  readonly ready: boolean;
}

export type HostResponse =
  | { readonly requestId: string; readonly ok: true; readonly output: string }
  | { readonly requestId: string | null; readonly ok: true; readonly clis: readonly CliStatus[] }
  | { readonly requestId: string | null; readonly ok: true; readonly consent: "granted" | "revoked" }
  | { readonly requestId: string | null; readonly ok: false; readonly error: { readonly code: HostErrorCode; readonly message: string } };

export interface HostDependencies {
  readonly config: BridgeConfig;
  /** Empty, owner-only working directory used as the CLI's cwd (see `ensureRunDir`). */
  readonly runDir: string;
  readonly rateLimiter: RateLimiter;
  readonly now: () => number;
  /** Injectable for tests; production uses {@link runCli}. */
  readonly run?: (options: RunOptions) => Promise<RunResult>;
  /** Injectable for tests; production uses {@link isBinaryOnPath}. */
  readonly checkCli?: (binary: string, pathValue: string | undefined) => Promise<boolean>;
  /** Process environment used to build the child env. Injectable for tests. */
  readonly env: Readonly<Record<string, string | undefined>>;
}

function failure(requestId: string | null, code: HostErrorCode): HostResponse {
  return { requestId, ok: false, error: { code, message: HOST_ERROR_MESSAGES[code] } };
}

/** Handles one decoded message body and returns the response to send. Never throws. */
export async function handleBody(body: Uint8Array, deps: HostDependencies): Promise<HostResponse> {
  let parsed: unknown;
  try {
    parsed = JSON.parse(new TextDecoder().decode(body)) as unknown;
  } catch {
    return failure(null, "BAD_REQUEST");
  }

  if (typeof parsed === "object" && parsed !== null && !Array.isArray(parsed) && (parsed as { action?: unknown }).action === "health") {
    const healthReq = validateHealthRequest(parsed);
    if (!healthReq.ok) {
      return failure(requestIdOf(parsed), "BAD_REQUEST");
    }
    const check = deps.checkCli ?? isBinaryOnPath;
    const clis: CliStatus[] = [];
    for (const cli of CLI_NAMES) {
      const def = CLI_TABLE[cli];
      const childEnv = buildChildEnv(deps.env, def, deps.config.extraEnv);
      const ready = deps.config.enabledClis.has(cli) && (await check(def.binary, childEnv["PATH"]));
      clis.push({ cli, ready });
    }
    return { requestId: healthReq.request.requestId ?? null, ok: true, clis };
  }

  if (
    typeof parsed === "object" &&
    parsed !== null &&
    !Array.isArray(parsed) &&
    ((parsed as { action?: unknown }).action === "consent_grant" ||
      (parsed as { action?: unknown }).action === "consent_revoke")
  ) {
    return handleConsentAction(parsed as Record<string, unknown>, deps);
  }

  const validation = validateRunRequest(parsed);
  if (!validation.ok) {
    return failure(requestIdOf(parsed), "BAD_REQUEST");
  }
  const request = validation.request;

  if (!deps.config.allowedOrigins.has(request.origin)) {
    return failure(request.requestId, "ORIGIN_NOT_ALLOWED");
  }

  if (!deps.config.enabledClis.has(request.cli)) {
    return failure(request.requestId, "CLI_NOT_ENABLED");
  }

  const now = deps.now();
  const consents = await readConsents(deps.config.configDir);
  if (!hasActiveConsent(consents, request.origin, now, request.cli)) {
    return failure(request.requestId, "CONSENT_REQUIRED");
  }

  if (!deps.rateLimiter.take(request.origin, now)) {
    return failure(request.requestId, "RATE_LIMITED");
  }

  return execute(request, deps);
}

async function execute(request: RunRequest, deps: HostDependencies): Promise<HostResponse> {
  const cli = CLI_TABLE[request.cli];
  const run = deps.run ?? runCli;
  const result = await run({
    binary: cli.binary,
    args: cli.buildArgs({ model: request.model, prompt: request.prompt }),
    env: buildChildEnv(deps.env, cli, deps.config.extraEnv),
    cwd: deps.runDir,
  });
  if (!result.ok) return failure(request.requestId, result.code);
  return { requestId: request.requestId, ok: true, output: result.output };
}

/**
 * Consent sync from the extension (ADR-0014): the extension is the only writer that can reach this
 * port (native messaging manifest `allowed_origins`), so this is the one place where a browser
 * approval becomes host consent. A grant still needs the origin in the operator's allowlist and the
 * CLI enabled in config; the TTL is the host's own limit, not the browser's.
 */
async function handleConsentAction(parsed: Record<string, unknown>, deps: HostDependencies): Promise<HostResponse> {
  const requestId = requestIdOf(parsed);
  const origin = normalizeOrigin(parsed["origin"]);
  if (origin === null) return failure(requestId, "BAD_REQUEST");
  let cli: CliName | undefined;
  if (parsed["cli"] !== undefined) {
    if (!isCliName(parsed["cli"])) return failure(requestId, "BAD_REQUEST");
    cli = parsed["cli"];
  }

  // Store errors (disk full, permissions) must not escape: the host contract is that it never throws.
  // Nothing from the error is echoed back, and the extension keeps its own state when sync fails.
  if (parsed["action"] === "consent_revoke") {
    try {
      await revokeConsent(deps.config.configDir, origin, cli);
    } catch {
      return failure(requestId, "CLI_FAILED");
    }
    return { requestId, ok: true, consent: "revoked" };
  }

  if (cli === undefined) return failure(requestId, "BAD_REQUEST");
  if (!deps.config.allowedOrigins.has(origin)) return failure(requestId, "ORIGIN_NOT_ALLOWED");
  if (!deps.config.enabledClis.has(cli)) return failure(requestId, "CLI_NOT_ENABLED");
  try {
    await grantConsent(deps.config.configDir, origin, deps.now(), LIMITS.consentTtlMs, cli);
  } catch {
    return failure(requestId, "CLI_FAILED");
  }
  return { requestId, ok: true, consent: "granted" };
}

function requestIdOf(parsed: unknown): string | null {
  if (typeof parsed !== "object" || parsed === null) return null;
  const id = (parsed as { requestId?: unknown }).requestId;
  return typeof id === "string" && /^[A-Za-z0-9_-]{1,64}$/.test(id) ? id : null;
}

/**
 * Reads frames from `input`, handles them in order and writes one response frame per request.
 * A frame over the inbound cap ends the session after an error frame is written.
 */
export async function serve(
  input: AsyncIterable<Uint8Array>,
  write: (frame: Buffer) => void,
  deps: HostDependencies,
): Promise<void> {
  const decoder = new FrameDecoder();
  for await (const chunk of input) {
    let bodies: Uint8Array[];
    try {
      bodies = decoder.push(chunk);
    } catch {
      write(encodeFrame(failure(null, "FRAME_TOO_LARGE")));
      return;
    }
    for (const body of bodies) {
      write(encodeFrame(await handleBody(body, deps)));
    }
  }
}
