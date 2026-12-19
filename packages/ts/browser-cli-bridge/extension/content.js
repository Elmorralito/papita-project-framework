/* global chrome */
(() => {
  const CHANNEL = "papita-cli-bridge:v1";
  const ALLOWED_ACTIONS = new Set(["ping", "request_permission", "revoke_permission", "run"]);
  const REQUEST_ID_PATTERN = /^[A-Za-z0-9_-]{1,64}$/;

  if (window.location.origin === "null") return;

  window.postMessage(
    {
      channel: CHANNEL,
      direction: "from-extension",
      event: "ready",
      version: "0.1.0",
    },
    window.location.origin,
  );

  window.addEventListener("message", (event) => {
    if (event.source !== window) return;
    if (event.origin !== window.location.origin) return;
    const data = event.data;
    if (!data || typeof data !== "object" || Array.isArray(data)) return;
    if (data.channel !== CHANNEL || data.direction !== "from-page") return;
    if (typeof data.requestId !== "string" || !REQUEST_ID_PATTERN.test(data.requestId)) return;
    if (!ALLOWED_ACTIONS.has(data.action)) return;

    const reply = (payload) => {
      window.postMessage(
        {
          channel: CHANNEL,
          direction: "from-extension",
          requestId: data.requestId,
          ...payload,
        },
        window.location.origin,
      );
    };

    try {
      chrome.runtime.sendMessage(
        {
          requestId: data.requestId,
          action: data.action,
          payload: data.payload && typeof data.payload === "object" ? data.payload : {},
        },
        (response) => {
          if (chrome.runtime.lastError) {
            reply({
              ok: false,
              error: { code: "CLI_FAILED", message: "Extension background worker unavailable." },
            });
            return;
          }
          reply(
            response ?? {
              ok: false,
              error: { code: "CLI_FAILED", message: "Empty response from CLI bridge extension." },
            },
          );
        },
      );
    } catch {
      reply({
        ok: false,
        error: { code: "CLI_FAILED", message: "Failed to reach CLI bridge extension." },
      });
    }
  });
})();
