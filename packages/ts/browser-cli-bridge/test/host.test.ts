import { mkdtemp, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { encodeFrame, FRAME_HEADER_BYTES } from "../src/framing.js";
import { handleBody, serve, type HostDependencies } from "../src/host.js";
import { createRateLimiter, LIMITS } from "../src/policy.js";
import type { RunOptions, RunResult } from "../src/runner.js";
import { CONFIG_FILE, ensureRunDir, grantConsent, loadConfig, readConsents } from "../src/store.js";

const ORIGIN = "https://app.example.com";
const NOW = 1_700_000_000_000;

const envelope = (overrides: Record<string, unknown> = {}): Uint8Array =>
  new TextEncoder().encode(
    JSON.stringify({ requestId: "r1", origin: ORIGIN, cli: "claude", model: "sonnet", prompt: "hello", ...overrides }),
  );

describe("host", () => {
  let configDir: string;
  let runDir: string;
  let run: ReturnType<typeof vi.fn<(options: RunOptions) => Promise<RunResult>>>;

  const build = async (overrides: Partial<HostDependencies> = {}): Promise<HostDependencies> => ({
    config: await loadConfig(configDir),
    runDir,
    rateLimiter: createRateLimiter(),
    now: () => NOW,
    env: { PATH: "/usr/bin", HOME: "/srv/papita-test", ANTHROPIC_API_KEY: "test-placeholder-value", AWS_SECRET_ACCESS_KEY: "nope" },
    run,
    ...overrides,
  });

  beforeEach(async () => {
    configDir = await mkdtemp(join(tmpdir(), "bridge-host-"));
    runDir = await ensureRunDir(configDir);
    await writeFile(join(configDir, CONFIG_FILE), JSON.stringify({ allowedOrigins: [ORIGIN] }), { mode: 0o600 });
    await grantConsent(configDir, ORIGIN, NOW, LIMITS.consentTtlMs);
    run = vi.fn(async () => ({ ok: true, output: "answer" }) satisfies RunResult);
  });

  afterEach(async () => {
    await rm(configDir, { recursive: true, force: true });
  });

  it("runs an allowed, consented request and returns the output", async () => {
    const response = await handleBody(envelope(), await build());
    expect(response).toEqual({ requestId: "r1", ok: true, output: "answer" });
  });

  it("builds a non-agentic argv with the prompt after -- and the model as --model=", async () => {
    await handleBody(envelope({ prompt: "--tools Bash" }), await build());
    const options = run.mock.calls[0]?.[0];
    expect(options?.binary).toBe("claude");
    expect(options?.args.at(-2)).toBe("--");
    expect(options?.args.at(-1)).toBe("--tools Bash");
    expect(options?.args).toContain("--model=sonnet");
  });

  it("runs the CLI in the dedicated run directory", async () => {
    await handleBody(envelope(), await build());
    expect(run.mock.calls[0]?.[0].cwd).toBe(runDir);
  });

  it("gives the CLI only the allowlisted environment, not the parent's secrets", async () => {
    await handleBody(envelope(), await build());
    const env = run.mock.calls[0]?.[0].env ?? {};
    expect(env).not.toHaveProperty("ANTHROPIC_API_KEY");
    expect(env).not.toHaveProperty("AWS_SECRET_ACCESS_KEY");
    expect(env["PATH"]).toBe("/usr/bin");
  });

  it("forwards an operator-approved extra env name", async () => {
    await writeFile(
      join(configDir, CONFIG_FILE),
      JSON.stringify({ allowedOrigins: [ORIGIN], extraEnv: ["ANTHROPIC_API_KEY"] }),
      { mode: 0o600 },
    );
    await handleBody(envelope(), await build());
    expect(run.mock.calls[0]?.[0].env["ANTHROPIC_API_KEY"]).toBe("test-placeholder-value");
  });

  it("refuses an origin that is not on the allowlist, before consulting consent", async () => {
    const response = await handleBody(envelope({ origin: "https://evil.example.com" }), await build());
    expect(response).toMatchObject({ ok: false, error: { code: "ORIGIN_NOT_ALLOWED" } });
    expect(run).not.toHaveBeenCalled();
  });

  it("requires consent for an allowed origin that has none", async () => {
    await rm(join(configDir, "consent.json"), { force: true });
    const response = await handleBody(envelope(), await build());
    expect(response).toMatchObject({ ok: false, error: { code: "CONSENT_REQUIRED" } });
    expect(run).not.toHaveBeenCalled();
  });

  it("treats expired consent as no consent", async () => {
    const response = await handleBody(envelope(), await build({ now: () => NOW + LIMITS.consentTtlMs + 1 }));
    expect(response).toMatchObject({ ok: false, error: { code: "CONSENT_REQUIRED" } });
  });

  describe("consent sync from the extension", () => {
    const consentBody = (overrides: Record<string, unknown>): Uint8Array =>
      new TextEncoder().encode(JSON.stringify({ requestId: "c1", origin: ORIGIN, cli: "claude", ...overrides }));

    beforeEach(async () => {
      // Start from no consent so each test proves its own grant or revoke, not the shared fixture.
      await rm(join(configDir, "consent.json"), { force: true });
    });

    it("runs a request once the extension's approval has been synced with consent_grant", async () => {
      const deps = await build();
      expect(await handleBody(consentBody({ action: "consent_grant" }), deps)).toEqual({
        requestId: "c1",
        ok: true,
        consent: "granted",
      });
      expect(await handleBody(envelope(), deps)).toEqual({ requestId: "r1", ok: true, output: "answer" });
      expect(run).toHaveBeenCalledTimes(1);
    });

    it("refuses a grant for an origin outside the operator allowlist and writes nothing", async () => {
      const response = await handleBody(
        consentBody({ action: "consent_grant", origin: "https://evil.example.com" }),
        await build(),
      );
      expect(response).toMatchObject({ ok: false, error: { code: "ORIGIN_NOT_ALLOWED" } });
      expect(await readConsents(configDir)).toEqual({});
    });

    it("refuses a grant for a CLI that is not enabled in config", async () => {
      const response = await handleBody(consentBody({ action: "consent_grant", cli: "codex" }), await build());
      expect(response).toMatchObject({ ok: false, error: { code: "CLI_NOT_ENABLED" } });
      expect(await readConsents(configDir)).toEqual({});
    });

    it("rejects a grant without a CLI or with an unknown CLI name", async () => {
      expect(await handleBody(consentBody({ action: "consent_grant", cli: undefined }), await build())).toMatchObject({
        ok: false,
        error: { code: "BAD_REQUEST" },
      });
      expect(await handleBody(consentBody({ action: "consent_grant", cli: "sh -c" }), await build())).toMatchObject({
        ok: false,
        error: { code: "BAD_REQUEST" },
      });
    });

    it("consent_revoke removes the grant so the next run is refused", async () => {
      const deps = await build();
      await handleBody(consentBody({ action: "consent_grant" }), deps);
      expect(await handleBody(consentBody({ action: "consent_revoke" }), deps)).toEqual({
        requestId: "c1",
        ok: true,
        consent: "revoked",
      });
      expect(await handleBody(envelope(), deps)).toMatchObject({ ok: false, error: { code: "CONSENT_REQUIRED" } });
      expect(run).not.toHaveBeenCalled();
    });

    it("returns a generic failure instead of throwing when the consent store cannot be written", async () => {
      const base = await build();
      // config.json is a regular file, so a directory beneath it can never be created.
      const deps = { ...base, config: { ...base.config, configDir: join(configDir, CONFIG_FILE, "unwritable") } };
      for (const action of ["consent_grant", "consent_revoke"]) {
        const response = await handleBody(consentBody({ action }), deps);
        expect(response).toEqual({
          requestId: "c1",
          ok: false,
          error: { code: "CLI_FAILED", message: "The CLI did not complete successfully." },
        });
      }
    });
  });

  it("rate-limits an origin after its quota within the window", async () => {
    const deps = await build({ rateLimiter: createRateLimiter(1, 60_000) });
    expect((await handleBody(envelope(), deps)).ok).toBe(true);
    expect(await handleBody(envelope({ requestId: "r2" }), deps)).toMatchObject({
      ok: false,
      error: { code: "RATE_LIMITED" },
    });
  });

  it("answers malformed JSON with BAD_REQUEST and no request id", async () => {
    const response = await handleBody(new TextEncoder().encode("{not json"), await build());
    expect(response).toEqual({
      requestId: null,
      ok: false,
      error: { code: "BAD_REQUEST", message: "The request was not valid." },
    });
  });

  it("echoes a valid-looking request id even when the rest of the envelope is invalid", async () => {
    const response = await handleBody(envelope({ cli: "rm" }), await build());
    expect(response).toMatchObject({ requestId: "r1", ok: false, error: { code: "BAD_REQUEST" } });
  });

  it("maps runner failures to generic codes and messages", async () => {
    run.mockResolvedValueOnce({ ok: false, code: "CLI_FAILED" });
    const response = await handleBody(envelope(), await build());
    expect(response).toEqual({
      requestId: "r1",
      ok: false,
      error: { code: "CLI_FAILED", message: "The CLI did not complete successfully." },
    });
  });

  it("never echoes the prompt or raw CLI text back in an error", async () => {
    run.mockResolvedValueOnce({ ok: false, code: "TIMEOUT" });
    const response = await handleBody(envelope({ prompt: "PRIVATE-PROMPT-TEXT" }), await build());
    expect(JSON.stringify(response)).not.toContain("PRIVATE-PROMPT-TEXT");
  });

  it("answers health probes respecting enabledClis without leaking paths or env", async () => {
    await writeFile(
      join(configDir, CONFIG_FILE),
      JSON.stringify({ allowedOrigins: [ORIGIN], enabledClis: ["claude", "cursor"] }),
      { mode: 0o600 },
    );
    const checkCli = vi.fn(async () => true);
    const response = await handleBody(
      new TextEncoder().encode(JSON.stringify({ action: "health", requestId: "h1" })),
      await build({ checkCli }),
    );
    expect(response).toEqual({
      requestId: "h1",
      ok: true,
      clis: [
        { cli: "claude", ready: true },
        { cli: "codex", ready: false },
        { cli: "cursor", ready: true },
      ],
    });
    expect(JSON.stringify(response)).not.toContain("/usr/bin");
    expect(JSON.stringify(response)).not.toContain("ANTHROPIC_API_KEY");
    expect(run).not.toHaveBeenCalled();
  });

  it("refuses codex and cursor unless explicitly enabled in config.json and consented per CLI", async () => {
    // Default config only enables claude
    const disabled = await handleBody(envelope({ cli: "codex", prompt: "hi" }), await build());
    expect(disabled).toMatchObject({ ok: false, error: { code: "CLI_NOT_ENABLED" } });
    expect(run).not.toHaveBeenCalled();

    // Enable codex and cursor in config, but only claude has consent from beforeEach
    await writeFile(
      join(configDir, CONFIG_FILE),
      JSON.stringify({ allowedOrigins: [ORIGIN], enabledClis: ["claude", "codex", "cursor"] }),
      { mode: 0o600 },
    );
    const unconsented = await handleBody(envelope({ cli: "codex", prompt: "hi" }), await build());
    expect(unconsented).toMatchObject({ ok: false, error: { code: "CONSENT_REQUIRED" } });
    expect(run).not.toHaveBeenCalled();

    await grantConsent(configDir, ORIGIN, NOW, LIMITS.consentTtlMs, "codex");
    await grantConsent(configDir, ORIGIN, NOW, LIMITS.consentTtlMs, "cursor");

    await handleBody(envelope({ cli: "codex", model: "gpt-5", prompt: "hi" }), await build());
    expect(run.mock.calls[0]?.[0].binary).toBe("codex");
    expect(run.mock.calls[0]?.[0].args).toContain("read-only");

    await handleBody(envelope({ cli: "cursor", model: "auto", prompt: "hi" }), await build());
    expect(run.mock.calls[1]?.[0].binary).toBe("cursor");
    expect(run.mock.calls[1]?.[0].args).toContain("--mode=ask");
  });

  describe("serve", () => {
    async function* chunksOf(...frames: Uint8Array[]): AsyncGenerator<Uint8Array> {
      for (const frame of frames) yield frame;
    }

    it("writes one response frame per request, in order", async () => {
      const written: Buffer[] = [];
      const frames = [encodeFrame(JSON.parse(Buffer.from(envelope()).toString())), encodeFrame({ requestId: "r2", origin: "https://evil.example.com", cli: "claude", prompt: "x" })];
      await serve(chunksOf(...frames), (frame) => written.push(frame), await build());
      const bodies = written.map((frame) => JSON.parse(frame.subarray(FRAME_HEADER_BYTES).toString("utf8")) as unknown);
      expect(bodies).toEqual([
        { requestId: "r1", ok: true, output: "answer" },
        expect.objectContaining({ requestId: "r2", ok: false, error: expect.objectContaining({ code: "ORIGIN_NOT_ALLOWED" }) }),
      ]);
    });

    it("ends the session with FRAME_TOO_LARGE when a frame declares an oversized body", async () => {
      const written: Buffer[] = [];
      const header = Buffer.alloc(FRAME_HEADER_BYTES);
      header.writeUInt32LE(LIMITS.inboundFrameBytes + 1, 0);
      await serve(chunksOf(header), (frame) => written.push(frame), await build());
      expect(written).toHaveLength(1);
      expect(written[0]?.subarray(FRAME_HEADER_BYTES).toString()).toContain("FRAME_TOO_LARGE");
      expect(run).not.toHaveBeenCalled();
    });
  });
});
