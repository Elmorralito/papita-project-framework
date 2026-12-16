export const BRIDGE_CHANNEL = "papita-cli-bridge:v1";
export const NATIVE_HOST_NAME = "com.papita.cli_bridge";
export const STORAGE_KEY = "approvedOrigins";
export const CONSENT_TTL_MS = 8 * 60 * 60 * 1000;
/** After a denial, a page cannot reopen the consent window for the same (origin, cli) for this long. */
export const DENIAL_COOLDOWN_MS = 60 * 1000;
export const MAX_PROMPT_BYTES = 16 * 1024;
export const REQUEST_ID_PATTERN = /^[A-Za-z0-9_-]{1,64}$/;
export const MODEL_PATTERN = /^[A-Za-z0-9._:-]{1,64}$/;

export const CLI_RISK_NOTES = Object.freeze({
  claude: {
    label: "Claude Code CLI (claude)",
    flagsSummary: "Non-agentic (-p --tools '' --strict-mcp-config --no-session-persistence)",
    toolsDisabled: true,
  },
  codex: {
    label: "OpenAI Codex CLI (codex)",
    flagsSummary: "Read-only ephemeral (--ask-for-approval never exec --sandbox read-only --ephemeral; may read local files if enabled)",
    toolsDisabled: false,
  },
  cursor: {
    label: "Cursor Agent CLI (cursor)",
    flagsSummary: "Ask mode, sandbox enabled (agent -p --mode=ask --sandbox enabled; may read local files if enabled)",
    toolsDisabled: false,
  },
});

export function isCliKey(value) {
  return typeof value === "string" && Object.prototype.hasOwnProperty.call(CLI_RISK_NOTES, value);
}

export function consentStorageKey(origin, cli) {
  return `${origin}|${cli}`;
}

export function parseConsentStorageKey(rawKey) {
  if (typeof rawKey !== "string") return null;
  const sep = rawKey.indexOf("|");
  if (sep < 0) return null;
  const origin = normalizeCanonicalOrigin(rawKey.slice(0, sep));
  const cli = rawKey.slice(sep + 1);
  if (!origin || !isCliKey(cli)) return null;
  return { origin, cli, key: consentStorageKey(origin, cli) };
}

export function normalizeCanonicalOrigin(value) {
  if (typeof value !== "string" || value.length > 2048 || value.includes("*")) return null;
  let url;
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

export function extractTrustedSenderOrigin(sender, runtimeId) {
  if (typeof runtimeId !== "string" || runtimeId === "") return null;
  if (!sender || sender.id !== runtimeId) return null;
  let candidate = typeof sender.origin === "string" ? sender.origin : "";
  if (!candidate && sender.tab && typeof sender.tab.url === "string") {
    try {
      candidate = new URL(sender.tab.url).origin;
    } catch {
      return null;
    }
  }
  return normalizeCanonicalOrigin(candidate);
}

/**
 * Accepts only extension-owned pages (`popup.html`, `consent.html`). Note that Chrome sets
 * `sender.tab` on popup windows created via `chrome.windows.create({ type: "popup" })`, so
 * extension pages are verified by `sender.url` / `sender.origin === chrome-extension://<id>`.
 */
export function isExtensionInternalSender(sender, runtimeId) {
  if (typeof runtimeId !== "string" || runtimeId === "") return false;
  if (!sender || sender.id !== runtimeId) return false;
  const extensionOrigin = `chrome-extension://${runtimeId}`;
  if (sender.origin !== undefined && sender.origin !== extensionOrigin) return false;
  if (typeof sender.url === "string") {
    return sender.url.startsWith(`${extensionOrigin}/`);
  }
  return sender.origin === extensionOrigin && (sender.tab === undefined || sender.tab === null);
}

export function pruneConsents(rawMap, now) {
  const active = {};
  if (!rawMap || typeof rawMap !== "object" || Array.isArray(rawMap)) return active;
  for (const [rawKey, record] of Object.entries(rawMap)) {
    const parsed = parseConsentStorageKey(rawKey);
    if (!parsed || !record || typeof record !== "object") continue;
    const { granted, expiresAt, grantedAt } = record;
    if (granted === true && typeof expiresAt === "number" && Number.isFinite(expiresAt) && expiresAt > now) {
      active[parsed.key] = {
        origin: parsed.origin,
        cli: parsed.cli,
        granted: true,
        grantedAt: typeof grantedAt === "number" ? grantedAt : now,
        expiresAt,
      };
    }
  }
  return active;
}

export function hasConsentForOriginCli(consents, origin, cli, now) {
  const entry = consents[consentStorageKey(origin, cli)];
  return Boolean(entry && entry.granted === true && typeof entry.expiresAt === "number" && entry.expiresAt > now);
}

function hasAnyConsentForOrigin(consents, origin, now) {
  return Object.values(consents).some(
    (entry) => entry.origin === origin && entry.granted === true && entry.expiresAt > now,
  );
}

/**
 * Mirrors a consent change into the native host, which is the authority for `run`. Resolves
 * `{ ok: false }` when the host refuses or cannot be reached, so the caller can keep local state
 * unchanged.
 */
async function syncNativeConsent(deps, action, origin, cli) {
  const payload = cli === undefined ? { action, origin } : { action, origin, cli };
  try {
    const response = await deps.sendNative({ ...payload, requestId: "consent-sync" });
    return { ok: Boolean(response?.ok) };
  } catch {
    return { ok: false };
  }
}

function consentSyncFailure() {
  return { ok: false, error: { code: "CLI_FAILED", message: "The local CLI bridge could not update consent." } };
}

function isValidPromptValue(prompt) {
  if (typeof prompt !== "string" || prompt.trim() === "") return false;
  if (prompt.includes("\u0000")) return false;
  return new TextEncoder().encode(prompt).byteLength <= MAX_PROMPT_BYTES;
}

export async function handleBridgeMessage(message, sender, deps) {
  const now = deps.now();
  if (!message || typeof message !== "object" || Array.isArray(message)) {
    return { ok: false, error: { code: "BAD_REQUEST", message: "The request was not valid." } };
  }

  // Internal messages from extension popup or consent window require extension-page sender identity.
  if (
    message.type === "consent_decision" ||
    message.type === "popup_get_state" ||
    message.type === "popup_revoke_origin"
  ) {
    if (!isExtensionInternalSender(sender, deps.runtimeId)) {
      return { ok: false, error: { code: "BAD_REQUEST", message: "The request was not valid." } };
    }

    if (message.type === "consent_decision") {
      const consentId = typeof message.consentId === "string" ? message.consentId : "";
      const entry = deps.pendingConsents.get(consentId);
      if (!entry || typeof entry.resolve !== "function") return { ok: false };
      deps.pendingConsents.delete(consentId);
      if (!message.granted) {
        entry.resolve({ granted: false });
        return { ok: true };
      }
      // Approval only counts once the native host (the authority for `run`) has recorded it.
      const synced = await syncNativeConsent(deps, "consent_grant", entry.origin, entry.cli);
      if (!synced.ok) {
        entry.resolve({ granted: false });
        return { ok: true };
      }
      const current = pruneConsents(await deps.storageGet(), now);
      current[consentStorageKey(entry.origin, entry.cli)] = {
        origin: entry.origin,
        cli: entry.cli,
        granted: true,
        grantedAt: now,
        expiresAt: now + CONSENT_TTL_MS,
      };
      await deps.storageSet(current);
      entry.resolve({ granted: true });
      return { ok: true };
    }

    if (message.type === "popup_get_state") {
      const approved = pruneConsents(await deps.storageGet(), now);
      let nativeHealth = { ok: false, clis: [] };
      try {
        const res = await deps.sendNative({ action: "health", requestId: "popup-health" });
        nativeHealth = {
          ok: Boolean(res?.ok),
          clis: Array.isArray(res?.clis) ? res.clis : [],
        };
      } catch {
        nativeHealth = { ok: false, clis: [] };
      }
      return { ok: true, approved, nativeHealth };
    }

    const current = pruneConsents(await deps.storageGet(), now);
    const parsedKey = typeof message.key === "string" ? parseConsentStorageKey(message.key) : null;
    const targetOrigin = parsedKey ? parsedKey.origin : normalizeCanonicalOrigin(message.origin);
    if (!targetOrigin) return { ok: true };
    const synced = await syncNativeConsent(deps, "consent_revoke", targetOrigin, parsedKey?.cli);
    if (!synced.ok) return consentSyncFailure();
    if (parsedKey) {
      delete current[parsedKey.key];
    } else {
      for (const [key, entry] of Object.entries(current)) {
        if (entry.origin === targetOrigin) delete current[key];
      }
    }
    await deps.storageSet(current);
    return { ok: true };
  }

  // Webpage bridge messages: strictly derive origin from sender (never trust message.origin).
  const origin = extractTrustedSenderOrigin(sender, deps.runtimeId);
  if (!origin) {
    return {
      ok: false,
      error: { code: "ORIGIN_NOT_ALLOWED", message: "This site is not allowed to use the bridge." },
    };
  }

  const action = message.action;
  const payload = message.payload && typeof message.payload === "object" && !Array.isArray(message.payload)
    ? message.payload
    : {};
  const consents = pruneConsents(await deps.storageGet(), now);

  if (action === "ping") {
    const requestedCli = isCliKey(payload.cli) ? payload.cli : null;
    const originGranted = requestedCli
      ? hasConsentForOriginCli(consents, origin, requestedCli, now)
      : hasAnyConsentForOrigin(consents, origin, now);
    let nativeHostReady = false;
    let clis = [];
    if (originGranted) {
      try {
        const health = await deps.sendNative({ action: "health", requestId: "ping-health" });
        nativeHostReady = Boolean(health?.ok);
        clis = Array.isArray(health?.clis) ? health.clis : [];
      } catch {
        nativeHostReady = false;
      }
    }
    return {
      ok: true,
      installed: true,
      version: "0.1.0",
      originGranted,
      nativeHostReady,
      clis,
    };
  }

  if (action === "request_permission") {
    const cli = payload.cli === undefined ? "claude" : payload.cli;
    if (!isCliKey(cli)) {
      return { ok: false, error: { code: "BAD_REQUEST", message: "The request was not valid." } };
    }
    if (hasConsentForOriginCli(consents, origin, cli, now)) {
      return { ok: true, granted: true };
    }
    const inflightKey = consentStorageKey(origin, cli);
    // Pages cannot reopen the consent window straight after a denial (no forcePrompt bypass).
    const cooldownUntil = deps.denials?.get(inflightKey);
    if (cooldownUntil !== undefined) {
      if (deps.now() < cooldownUntil) return { ok: true, granted: false };
      deps.denials?.delete(inflightKey);
    }
    const existing = deps.inflightPrompts?.get(inflightKey);
    if (existing) {
      const pendingDecision = await existing;
      return { ok: true, granted: Boolean(pendingDecision?.granted) };
    }
    const promptPromise = Promise.resolve(deps.openConsentPrompt(origin, cli));
    deps.inflightPrompts?.set(inflightKey, promptPromise);
    try {
      const decision = await promptPromise;
      const granted = Boolean(decision?.granted);
      if (!granted) deps.denials?.set(inflightKey, deps.now() + DENIAL_COOLDOWN_MS);
      return { ok: true, granted };
    } finally {
      deps.inflightPrompts?.delete(inflightKey);
    }
  }

  if (action === "revoke_permission") {
    const cli = payload.cli;
    if (cli !== undefined && !isCliKey(cli)) {
      return { ok: false, error: { code: "BAD_REQUEST", message: "The request was not valid." } };
    }
    const synced = await syncNativeConsent(deps, "consent_revoke", origin, cli);
    if (!synced.ok) return consentSyncFailure();
    if (cli !== undefined) {
      delete consents[consentStorageKey(origin, cli)];
    } else {
      for (const [key, entry] of Object.entries(consents)) {
        if (entry.origin === origin) delete consents[key];
      }
    }
    await deps.storageSet(consents);
    return { ok: true, granted: false };
  }

  if (action === "run") {
    const requestId = message.requestId;
    if (typeof requestId !== "string" || !REQUEST_ID_PATTERN.test(requestId)) {
      return {
        requestId: null,
        ok: false,
        error: { code: "BAD_REQUEST", message: "The request was not valid." },
      };
    }
    const { cli, model, prompt } = payload;
    if (!isCliKey(cli) || !isValidPromptValue(prompt)) {
      return {
        requestId,
        ok: false,
        error: { code: "BAD_REQUEST", message: "The request was not valid." },
      };
    }
    if (!hasConsentForOriginCli(consents, origin, cli, now)) {
      return {
        requestId,
        ok: false,
        error: { code: "CONSENT_REQUIRED", message: "Consent is required or has expired for this site." },
      };
    }
    if (model !== undefined && (typeof model !== "string" || !MODEL_PATTERN.test(model))) {
      return {
        requestId,
        ok: false,
        error: { code: "BAD_REQUEST", message: "The request was not valid." },
      };
    }
    try {
      const envelope = {
        requestId,
        origin,
        cli,
        prompt,
        ...(model === undefined ? {} : { model }),
      };
      return await deps.sendNative(envelope);
    } catch {
      return {
        requestId,
        ok: false,
        error: { code: "CLI_FAILED", message: "The native messaging host is unavailable." },
      };
    }
  }

  return { ok: false, error: { code: "BAD_REQUEST", message: "The request was not valid." } };
}

/**
 * Persistent Native Messaging port transport that generates an internal UUID wire ID per call so
 * concurrent callers from different origins (or concurrent health checks) can never hijack each
 * other's replies by reusing a requestId.
 */
export function createNativePortTransport({
  connectNative,
  randomUUID,
  getDisconnectError = () => undefined,
  timeoutMs = 95_000,
  scheduleTimer = globalThis.setTimeout,
  cancelTimer = globalThis.clearTimeout,
}) {
  const pendingNative = new Map();
  let nativePort = null;

  function rejectAllPending(message) {
    for (const [wireId, pending] of pendingNative.entries()) {
      cancelTimer(pending.timer);
      pendingNative.delete(wireId);
      pending.reject(new Error(message));
    }
  }

  function ensurePort() {
    if (nativePort) return nativePort;
    const port = connectNative();
    port.onMessage.addListener((response) => {
      if (!response || typeof response !== "object") return;
      const wireId = typeof response.requestId === "string" ? response.requestId : null;
      if (!wireId) {
        rejectAllPending("Native messaging framing error.");
        return;
      }
      const pending = pendingNative.get(wireId);
      if (!pending) return;
      cancelTimer(pending.timer);
      pendingNative.delete(wireId);
      pending.resolve({
        ...response,
        requestId: pending.callerRequestId === undefined ? null : pending.callerRequestId,
      });
    });
    port.onDisconnect.addListener(() => {
      if (nativePort === port) nativePort = null;
      const msg = getDisconnectError() || "Native messaging host disconnected.";
      rejectAllPending(msg);
    });
    nativePort = port;
    return port;
  }

  function sendNative(message) {
    const callerRequestId = message?.requestId;
    const wireId = randomUUID();
    const envelope = { ...message, requestId: wireId };

    return new Promise((resolve, reject) => {
      let port;
      try {
        port = ensurePort();
      } catch (err) {
        reject(err instanceof Error ? err : new Error("Native messaging host unavailable."));
        return;
      }
      const timer = scheduleTimer(() => {
        pendingNative.delete(wireId);
        reject(new Error("Native messaging host timed out."));
      }, timeoutMs);
      pendingNative.set(wireId, { callerRequestId, resolve, reject, timer });
      try {
        port.postMessage(envelope);
      } catch (err) {
        cancelTimer(timer);
        pendingNative.delete(wireId);
        reject(err instanceof Error ? err : new Error("Failed to post message to native host."));
      }
    });
  }

  return { sendNative };
}

