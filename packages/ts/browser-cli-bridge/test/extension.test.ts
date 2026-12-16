import { readFileSync } from "node:fs";
import { describe, expect, it, vi } from "vitest";

import { LIMITS } from "../src/policy.js";
import {
  CONSENT_TTL_MS,
  DENIAL_COOLDOWN_MS,
  consentStorageKey,
  createNativePortTransport,
  extractTrustedSenderOrigin,
  handleBridgeMessage,
  isExtensionInternalSender,
  pruneConsents,
  type BridgeMessageDeps,
  type NativePortLike,
  type PendingConsentEntry,
  type StoredConsentMap,
} from "../extension/shared.js";

const RUNTIME_ID = "abcdefghijklmnopabcdefghijklmnop";
const NOW = 1_700_000_000_000;

function makeDeps(initial: StoredConsentMap = {}, overrides: Partial<BridgeMessageDeps> = {}) {
  let store: StoredConsentMap = { ...initial };
  const sendNative = vi.fn(async (payload: Record<string, unknown>) => {
    if (payload["action"] === "health") {
      return { requestId: payload["requestId"] ?? null, ok: true, clis: [{ cli: "claude", ready: true }] };
    }
    return { requestId: payload["requestId"], ok: true, output: "native-reply" };
  });
  const openConsentPrompt = vi.fn(async () => ({ granted: false }));
  const deps: BridgeMessageDeps = {
    runtimeId: RUNTIME_ID,
    now: () => NOW,
    storageGet: async () => store,
    storageSet: async (next) => {
      store = next;
    },
    sendNative,
    openConsentPrompt,
    pendingConsents: new Map<string, PendingConsentEntry>(),
    inflightPrompts: new Map(),
    ...overrides,
  };
  return { deps, getStore: () => store, sendNative, openConsentPrompt };
}

describe("MV3 extension security helpers", () => {
  it("matches the native host consent TTL", () => {
    expect(CONSENT_TTL_MS).toBe(LIMITS.consentTtlMs);
  });

  it("extracts sender origin only when sender.id matches runtimeId and ignores paths/wildcards", () => {
    expect(extractTrustedSenderOrigin({ id: RUNTIME_ID, origin: "http://localhost:5173" }, RUNTIME_ID)).toBe(
      "http://localhost:5173",
    );
    expect(
      extractTrustedSenderOrigin(
        { id: RUNTIME_ID, tab: { url: "https://app.example.com/reports?a=1#h" } },
        RUNTIME_ID,
      ),
    ).toBe("https://app.example.com");
    expect(extractTrustedSenderOrigin({ id: "other-extension-id", origin: "http://localhost:5173" }, RUNTIME_ID)).toBeNull();
    expect(extractTrustedSenderOrigin({ id: RUNTIME_ID, origin: "chrome-extension://abc" }, RUNTIME_ID)).toBeNull();
    expect(extractTrustedSenderOrigin({ id: RUNTIME_ID, origin: "null" }, RUNTIME_ID)).toBeNull();
  });

  it("recognizes extension-owned popup and consent windows (even when Chrome sets sender.tab)", () => {
    expect(
      isExtensionInternalSender(
        {
          id: RUNTIME_ID,
          origin: `chrome-extension://${RUNTIME_ID}`,
          url: `chrome-extension://${RUNTIME_ID}/consent.html?consentId=1`,
          tab: { url: `chrome-extension://${RUNTIME_ID}/consent.html?consentId=1` },
        },
        RUNTIME_ID,
      ),
    ).toBe(true);
    expect(
      isExtensionInternalSender(
        { id: RUNTIME_ID, origin: `chrome-extension://${RUNTIME_ID}` },
        RUNTIME_ID,
      ),
    ).toBe(true);
    expect(
      isExtensionInternalSender(
        {
          id: RUNTIME_ID,
          origin: "http://localhost:5173",
          url: "http://localhost:5173/dashboard",
          tab: { url: "http://localhost:5173/dashboard" },
        },
        RUNTIME_ID,
      ),
    ).toBe(false);
    expect(
      isExtensionInternalSender(
        { id: "wrong", origin: `chrome-extension://${RUNTIME_ID}`, url: `chrome-extension://${RUNTIME_ID}/popup.html` },
        RUNTIME_ID,
      ),
    ).toBe(false);
  });

  it("ignores spoofed message.origin and scopes consent strictly per (origin, cli)", async () => {
    const { deps, openConsentPrompt } = makeDeps();
    openConsentPrompt.mockResolvedValueOnce({ granted: true });

    const sender = {
      id: RUNTIME_ID,
      origin: "http://localhost:5173",
      tab: { url: "http://localhost:5173/settings" },
    };

    const perm = await handleBridgeMessage(
      { action: "request_permission", origin: "https://evil.example.com", payload: { cli: "claude" } },
      sender,
      deps,
    );
    expect(perm).toEqual({ ok: true, granted: true });
    expect(openConsentPrompt).toHaveBeenCalledWith("http://localhost:5173", "claude");

    // Grant active consent ONLY for claude on localhost:5173
    const active = makeDeps({
      [consentStorageKey("http://localhost:5173", "claude")]: {
        origin: "http://localhost:5173",
        cli: "claude",
        granted: true,
        grantedAt: NOW,
        expiresAt: NOW + CONSENT_TTL_MS,
      },
    });

    // Running codex must fail CONSENT_REQUIRED because consent was only granted for claude
    const wrongCli = await handleBridgeMessage(
      {
        action: "run",
        requestId: "req-codex",
        payload: { cli: "codex", model: "gpt-5", prompt: "Summarize" },
      },
      sender,
      active.deps,
    );
    expect(wrongCli).toMatchObject({ requestId: "req-codex", ok: false, error: { code: "CONSENT_REQUIRED" } });
    expect(active.sendNative).not.toHaveBeenCalled();

    // Running claude succeeds and sends sender.origin (never spoofed message.origin)
    const res = await handleBridgeMessage(
      {
        action: "run",
        requestId: "req-1",
        origin: "https://trusted-victim.example.com",
        payload: { cli: "claude", model: "sonnet", prompt: "Summarize" },
      },
      sender,
      active.deps,
    );
    expect(res).toEqual({ requestId: "req-1", ok: true, output: "native-reply" });
    expect(active.sendNative).toHaveBeenCalledWith({
      requestId: "req-1",
      origin: "http://localhost:5173",
      cli: "claude",
      model: "sonnet",
      prompt: "Summarize",
    });
  });

  it("withholds CLI list from unconsented ping and deduplicates concurrent consent prompts", async () => {
    const sender = { id: RUNTIME_ID, origin: "http://localhost:5173", tab: { url: "http://localhost:5173/" } };
    const { deps, sendNative } = makeDeps();
    const unconsentedPing = await handleBridgeMessage({ action: "ping" }, sender, deps);
    expect(unconsentedPing).toEqual({
      ok: true,
      installed: true,
      version: "0.1.0",
      originGranted: false,
      nativeHostReady: false,
      clis: [],
    });
    expect(sendNative).not.toHaveBeenCalled();

    // Deduplicate concurrent request_permission for the same (origin, cli)
    const pendingConsents = new Map<string, PendingConsentEntry>();
    let resolvePrompt!: (r: { readonly granted: boolean }) => void;
    const inflight = new Promise<{ readonly granted: boolean }>((r) => {
      resolvePrompt = r;
    });
    const openConsentPrompt = vi.fn(() => inflight);
    const dedup = makeDeps({}, { pendingConsents, openConsentPrompt });
    const p1 = handleBridgeMessage({ action: "request_permission", payload: { cli: "claude" } }, sender, dedup.deps);
    const p2 = handleBridgeMessage({ action: "request_permission", payload: { cli: "claude" } }, sender, dedup.deps);
    resolvePrompt({ granted: true });
    expect(await Promise.all([p1, p2])).toEqual([
      { ok: true, granted: true },
      { ok: true, granted: true },
    ]);
    expect(openConsentPrompt).toHaveBeenCalledTimes(1);
    expect(dedup.deps.inflightPrompts?.size).toBe(0);
    expect(pendingConsents.size).toBe(0);
  });

  it("blocks content-script or external attempts to invoke internal popup/consent actions", async () => {
    const key = consentStorageKey("http://localhost:5173", "claude");
    const { deps, getStore } = makeDeps({
      [key]: {
        origin: "http://localhost:5173",
        cli: "claude",
        granted: true,
        grantedAt: NOW,
        expiresAt: NOW + CONSENT_TTL_MS,
      },
    });
    const pageSender = {
      id: RUNTIME_ID,
      origin: "http://localhost:5173",
      url: "http://localhost:5173/",
      tab: { url: "http://localhost:5173/" },
    };

    expect(
      await handleBridgeMessage({ type: "consent_decision", consentId: "c1", granted: true }, pageSender, deps),
    ).toMatchObject({ ok: false, error: { code: "BAD_REQUEST" } });
    expect(await handleBridgeMessage({ type: "popup_get_state" }, pageSender, deps)).toMatchObject({
      ok: false,
      error: { code: "BAD_REQUEST" },
    });
    expect(
      await handleBridgeMessage({ type: "popup_revoke_origin", key }, pageSender, deps),
    ).toMatchObject({ ok: false, error: { code: "BAD_REQUEST" } });
    expect(getStore()[key]).toBeDefined();
  });

  it("rejects run requests when consent is missing or expired and prunes stale/legacy records", async () => {
    const key = consentStorageKey("http://localhost:5173", "claude");
    const expired = makeDeps({
      [key]: {
        origin: "http://localhost:5173",
        cli: "claude",
        granted: true,
        grantedAt: NOW - CONSENT_TTL_MS - 10,
        expiresAt: NOW - 1,
      },
    });
    const sender = { id: RUNTIME_ID, origin: "http://localhost:5173", tab: { url: "http://localhost:5173/" } };

    const res = await handleBridgeMessage(
      { action: "run", requestId: "r-exp", payload: { cli: "claude", prompt: "hi" } },
      sender,
      expired.deps,
    );
    expect(res).toMatchObject({ requestId: "r-exp", ok: false, error: { code: "CONSENT_REQUIRED" } });
    expect(expired.sendNative).not.toHaveBeenCalled();

    expect(pruneConsents({ [key]: { granted: true, expiresAt: NOW }, "http://localhost:5173": { granted: true, expiresAt: NOW + 1000 } }, NOW)).toEqual({});
  });

  it("allows internal consent_decision (from popup tab) and popup_revoke_origin", async () => {
    const pendingConsents = new Map<string, PendingConsentEntry>();
    const resolvePrompt = vi.fn();
    pendingConsents.set("cid-1", {
      resolve: resolvePrompt,
      origin: "http://localhost:5173",
      cli: "cursor",
      windowId: 12,
    });
    const { deps, getStore } = makeDeps({}, { pendingConsents });
    const consentTabSender = {
      id: RUNTIME_ID,
      origin: `chrome-extension://${RUNTIME_ID}`,
      url: `chrome-extension://${RUNTIME_ID}/consent.html?consentId=cid-1`,
      tab: { url: `chrome-extension://${RUNTIME_ID}/consent.html?consentId=cid-1` },
    };

    const decided = await handleBridgeMessage(
      { type: "consent_decision", consentId: "cid-1", granted: true },
      consentTabSender,
      deps,
    );
    expect(decided).toEqual({ ok: true });
    expect(resolvePrompt).toHaveBeenCalledWith({ granted: true });
    const expectedKey = consentStorageKey("http://localhost:5173", "cursor");
    expect(getStore()[expectedKey]).toMatchObject({
      origin: "http://localhost:5173",
      cli: "cursor",
      granted: true,
      expiresAt: NOW + CONSENT_TTL_MS,
    });

    await handleBridgeMessage({ type: "popup_revoke_origin", key: expectedKey }, consentTabSender, deps);
    expect(getStore()[expectedKey]).toBeUndefined();
  });

  it("stores approval only after the native host records the grant", async () => {
    const pendingConsents = new Map<string, PendingConsentEntry>();
    const resolvePrompt = vi.fn();
    pendingConsents.set("cid-2", {
      resolve: resolvePrompt,
      origin: "http://localhost:5173",
      cli: "claude",
      windowId: 3,
    });
    const { deps, getStore, sendNative } = makeDeps({}, { pendingConsents });
    const consentTabSender = {
      id: RUNTIME_ID,
      origin: `chrome-extension://${RUNTIME_ID}`,
      url: `chrome-extension://${RUNTIME_ID}/consent.html?consentId=cid-2`,
      tab: { url: `chrome-extension://${RUNTIME_ID}/consent.html?consentId=cid-2` },
    };

    expect(
      await handleBridgeMessage({ type: "consent_decision", consentId: "cid-2", granted: true }, consentTabSender, deps),
    ).toEqual({ ok: true });
    expect(sendNative).toHaveBeenCalledWith(
      expect.objectContaining({ action: "consent_grant", origin: "http://localhost:5173", cli: "claude" }),
    );
    expect(resolvePrompt).toHaveBeenCalledWith({ granted: true });
    expect(getStore()[consentStorageKey("http://localhost:5173", "claude")]).toMatchObject({ granted: true });
  });

  it("does not store or report approval when the native host refuses the grant", async () => {
    const pendingConsents = new Map<string, PendingConsentEntry>();
    const resolvePrompt = vi.fn();
    pendingConsents.set("cid-3", {
      resolve: resolvePrompt,
      origin: "http://localhost:5173",
      cli: "claude",
      windowId: 4,
    });
    const refusingHost = vi.fn(async () => ({
      requestId: "consent-sync",
      ok: false,
      error: { code: "ORIGIN_NOT_ALLOWED", message: "The origin is not allowed." },
    }));
    const { deps, getStore } = makeDeps({}, { pendingConsents, sendNative: refusingHost });
    const consentTabSender = {
      id: RUNTIME_ID,
      origin: `chrome-extension://${RUNTIME_ID}`,
      url: `chrome-extension://${RUNTIME_ID}/consent.html?consentId=cid-3`,
      tab: { url: `chrome-extension://${RUNTIME_ID}/consent.html?consentId=cid-3` },
    };

    expect(
      await handleBridgeMessage({ type: "consent_decision", consentId: "cid-3", granted: true }, consentTabSender, deps),
    ).toEqual({ ok: true });
    expect(resolvePrompt).toHaveBeenCalledWith({ granted: false });
    expect(getStore()).toEqual({});
  });

  it("revoke clears local consent only after the native host confirms the revoke", async () => {
    const key = consentStorageKey("http://localhost:5173", "claude");
    const record = {
      origin: "http://localhost:5173",
      cli: "claude" as const,
      granted: true,
      grantedAt: NOW,
      expiresAt: NOW + CONSENT_TTL_MS,
    };
    const consentTabSender = {
      id: RUNTIME_ID,
      origin: `chrome-extension://${RUNTIME_ID}`,
      url: `chrome-extension://${RUNTIME_ID}/popup.html`,
      tab: { url: `chrome-extension://${RUNTIME_ID}/popup.html` },
    };

    const refused = makeDeps(
      { [key]: record },
      { sendNative: vi.fn(async () => ({ ok: false, error: { code: "CLI_NOT_ENABLED", message: "Disabled." } })) },
    );
    expect(
      await handleBridgeMessage({ type: "popup_revoke_origin", key }, consentTabSender, refused.deps),
    ).toMatchObject({ ok: false, error: { code: "CLI_FAILED" } });
    expect(refused.getStore()[key]).toBeDefined();

    const confirmed = makeDeps({ [key]: record });
    expect(await handleBridgeMessage({ type: "popup_revoke_origin", key }, consentTabSender, confirmed.deps)).toEqual({
      ok: true,
    });
    expect(confirmed.sendNative).toHaveBeenCalledWith(
      expect.objectContaining({ action: "consent_revoke", origin: "http://localhost:5173", cli: "claude" }),
    );
    expect(confirmed.getStore()[key]).toBeUndefined();
  });

  it("ignores forcePrompt from pages: a granted origin is never re-prompted", async () => {
    const key = consentStorageKey("http://localhost:5173", "claude");
    const openConsentPrompt = vi.fn(async () => ({ granted: false }));
    const { deps } = makeDeps(
      {
        [key]: {
          origin: "http://localhost:5173",
          cli: "claude",
          granted: true,
          grantedAt: NOW,
          expiresAt: NOW + CONSENT_TTL_MS,
        },
      },
      { openConsentPrompt },
    );
    const sender = { id: RUNTIME_ID, origin: "http://localhost:5173", tab: { url: "http://localhost:5173/" } };

    const res = await handleBridgeMessage(
      { action: "request_permission", payload: { cli: "claude", forcePrompt: true } },
      sender,
      deps,
    );
    expect(res).toEqual({ ok: true, granted: true });
    expect(openConsentPrompt).not.toHaveBeenCalled();
  });

  it("holds a page in a cooldown after a denial, then allows a new prompt", async () => {
    let clock = NOW;
    const openConsentPrompt = vi.fn(async () => ({ granted: false }));
    const { deps } = makeDeps({}, { now: () => clock, openConsentPrompt, denials: new Map<string, number>() });
    const sender = { id: RUNTIME_ID, origin: "http://localhost:5173", tab: { url: "http://localhost:5173/" } };
    const request = () => handleBridgeMessage({ action: "request_permission", payload: { cli: "claude" } }, sender, deps);

    expect(await request()).toEqual({ ok: true, granted: false });
    expect(openConsentPrompt).toHaveBeenCalledTimes(1);

    clock = NOW + DENIAL_COOLDOWN_MS - 1;
    expect(await request()).toEqual({ ok: true, granted: false });
    expect(openConsentPrompt).toHaveBeenCalledTimes(1);

    clock = NOW + DENIAL_COOLDOWN_MS;
    expect(await request()).toEqual({ ok: true, granted: false });
    expect(openConsentPrompt).toHaveBeenCalledTimes(2);
  });

  it("page revoke_permission syncs the revoke and keeps local consent when the host refuses", async () => {
    const key = consentStorageKey("http://localhost:5173", "claude");
    const record = {
      origin: "http://localhost:5173",
      cli: "claude" as const,
      granted: true,
      grantedAt: NOW,
      expiresAt: NOW + CONSENT_TTL_MS,
    };
    const sender = { id: RUNTIME_ID, origin: "http://localhost:5173", tab: { url: "http://localhost:5173/" } };

    const refused = makeDeps(
      { [key]: record },
      { sendNative: vi.fn(async () => ({ ok: false, error: { code: "CLI_NOT_ENABLED", message: "Disabled." } })) },
    );
    expect(
      await handleBridgeMessage({ action: "revoke_permission", payload: { cli: "claude" } }, sender, refused.deps),
    ).toMatchObject({ ok: false, error: { code: "CLI_FAILED" } });
    expect(refused.getStore()[key]).toBeDefined();

    const confirmed = makeDeps({ [key]: record });
    expect(
      await handleBridgeMessage({ action: "revoke_permission", payload: { cli: "claude" } }, sender, confirmed.deps),
    ).toEqual({ ok: true, granted: false });
    expect(confirmed.sendNative).toHaveBeenCalledWith(
      expect.objectContaining({ action: "consent_revoke", origin: "http://localhost:5173", cli: "claude" }),
    );
    expect(confirmed.getStore()[key]).toBeUndefined();
  });

  it("isolates concurrent native requests sharing caller requestIds with distinct internal wire IDs", async () => {
    let onMsg!: (res: Record<string, unknown>) => void;
    const posted: Array<Record<string, unknown>> = [];
    const port: NativePortLike = {
      onMessage: {
        addListener(fn) {
          onMsg = fn;
        },
      },
      onDisconnect: { addListener() {} },
      postMessage(msg) {
        posted.push(msg);
      },
    };
    let seq = 0;
    const { sendNative } = createNativePortTransport({
      connectNative: () => port,
      randomUUID: () => `wire-${++seq}`,
    });

    const siteA = sendNative({ requestId: "r-1", origin: "http://localhost:5173", cli: "claude", prompt: "A" });
    const siteB = sendNative({ requestId: "r-1", origin: "http://localhost:3000", cli: "claude", prompt: "B" });
    const health = sendNative({ action: "health" });
    expect(posted.map((p) => p["requestId"])).toEqual(["wire-1", "wire-2", "wire-3"]);

    onMsg({ requestId: "wire-2", ok: true, output: "output-B" });
    onMsg({ requestId: "wire-3", ok: true, clis: [] });
    onMsg({ requestId: "wire-1", ok: true, output: "output-A" });

    expect(await siteA).toEqual({ requestId: "r-1", ok: true, output: "output-A" });
    expect(await siteB).toEqual({ requestId: "r-1", ok: true, output: "output-B" });
    expect(await health).toEqual({ requestId: null, ok: true, clis: [] });
  });

  it("ignores consent_decision entries missing a valid consentId or resolver", async () => {
    const pendingConsents = new Map<string, PendingConsentEntry>();
    pendingConsents.set("bad", { origin: "http://localhost:5173", cli: "claude", windowId: null } as never);
    const { deps } = makeDeps({}, { pendingConsents });
    const consentTabSender = {
      id: RUNTIME_ID,
      origin: `chrome-extension://${RUNTIME_ID}`,
      url: `chrome-extension://${RUNTIME_ID}/consent.html?consentId=bad`,
    };
    expect(await handleBridgeMessage({ type: "consent_decision", consentId: "bad", granted: true }, consentTabSender, deps)).toEqual({
      ok: false,
    });
  });

  it("ships a hardened MV3 manifest without broad host permissions", () => {
    const manifestUrl = new URL("../extension/manifest.json", import.meta.url);
    const manifest = JSON.parse(readFileSync(manifestUrl, "utf8")) as {
      manifest_version: number;
      permissions: string[];
      background: { type: string };
      content_scripts: Array<{ matches: string[] }>;
    };
    expect(manifest.manifest_version).toBe(3);
    expect(manifest.permissions).toEqual(["nativeMessaging", "storage"]);
    expect(manifest.background.type).toBe("module");
    expect(manifest.content_scripts[0]?.matches.every((m) => m.includes("localhost") || m.includes("127.0.0.1"))).toBe(
      true,
    );
  });
});
