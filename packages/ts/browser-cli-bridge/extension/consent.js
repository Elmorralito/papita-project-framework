/* global chrome */
import { CLI_RISK_NOTES, isCliKey, normalizeCanonicalOrigin } from "./shared.js";

(() => {
  const params = new URLSearchParams(window.location.search);
  const consentId = params.get("consentId") || "";
  const origin = normalizeCanonicalOrigin(params.get("origin")) || "invalid origin";
  const rawCli = params.get("cli") || "claude";
  const cli = isCliKey(rawCli) ? rawCli : "claude";
  const note = CLI_RISK_NOTES[cli];

  const originEl = document.getElementById("origin-label");
  const cliEl = document.getElementById("cli-label");
  const modeNoteEl = document.getElementById("cli-mode-note");
  const ackCheckbox = document.getElementById("risk-ack");
  const allowBtn = document.getElementById("allow-btn");
  const denyBtn = document.getElementById("deny-btn");

  if (originEl) originEl.textContent = origin;
  if (cliEl) cliEl.textContent = note.label;
  if (modeNoteEl) modeNoteEl.textContent = note.flagsSummary;

  const canApprove = origin !== "invalid origin" && consentId !== "";
  ackCheckbox?.addEventListener("change", () => {
    if (allowBtn) allowBtn.disabled = !canApprove || !ackCheckbox.checked;
  });

  function decide(granted) {
    chrome.runtime.sendMessage({ type: "consent_decision", consentId, granted }, () => {
      window.close();
    });
  }

  allowBtn?.addEventListener("click", () => decide(true));
  denyBtn?.addEventListener("click", () => decide(false));
})();
