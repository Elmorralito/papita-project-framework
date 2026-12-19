/* global chrome */
import { NATIVE_HOST_NAME, STORAGE_KEY, createNativePortTransport, handleBridgeMessage } from "./shared.js";

/** Pending consent prompts keyed by consentId -> { resolve, promise, origin, cli, windowId }. */
const pendingConsents = new Map();
/** In-flight consent prompts deduplicated by origin|cli across async storage lookups. */
const inflightPrompts = new Map();
/**
 * Denial cooldowns keyed by origin|cli. In-memory only: MV3 may restart the service worker, which resets
 * the cooldown (the consent prompt itself still needs a user click, so this is a rate limit, not a lock).
 */
const denials = new Map();

const { sendNative } = createNativePortTransport({
  connectNative: () => chrome.runtime.connectNative(NATIVE_HOST_NAME),
  randomUUID: () => crypto.randomUUID(),
  getDisconnectError: () => chrome.runtime.lastError?.message,
});

async function storageGet() {
  const result = await chrome.storage.local.get(STORAGE_KEY);
  return result[STORAGE_KEY];
}

async function storageSet(value) {
  await chrome.storage.local.set({ [STORAGE_KEY]: value });
}

async function openConsentPrompt(origin, cli) {
  const consentId = `${Date.now()}-${crypto.randomUUID()}`;
  const url = chrome.runtime.getURL(
    `consent.html?consentId=${encodeURIComponent(consentId)}&origin=${encodeURIComponent(origin)}&cli=${encodeURIComponent(cli)}`,
  );

  let resolveDecision;
  const promise = new Promise((resolve) => {
    resolveDecision = resolve;
  });

  pendingConsents.set(consentId, { resolve: resolveDecision, promise, origin, cli, windowId: null });
  chrome.windows.create(
    {
      url,
      type: "popup",
      width: 500,
      height: 580,
      focused: true,
    },
    (win) => {
      if (chrome.runtime.lastError || !win) {
        pendingConsents.delete(consentId);
        resolveDecision({ granted: false });
        return;
      }
      const entry = pendingConsents.get(consentId);
      if (entry) {
        entry.windowId = win.id ?? null;
      }
    },
  );
  return promise;
}

chrome.windows.onRemoved.addListener((closedWindowId) => {
  for (const [consentId, entry] of pendingConsents.entries()) {
    if (entry.windowId === closedWindowId) {
      pendingConsents.delete(consentId);
      entry.resolve({ granted: false, reason: "closed" });
    }
  }
});

chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
  handleBridgeMessage(message, sender, {
    runtimeId: chrome.runtime.id,
    now: () => Date.now(),
    storageGet,
    storageSet,
    sendNative,
    openConsentPrompt,
    pendingConsents,
    inflightPrompts,
    denials,
  })
    .then(sendResponse)
    .catch(() => {
      sendResponse({ ok: false, error: { code: "CLI_FAILED", message: "Unexpected extension error." } });
    });
  return true;
});
