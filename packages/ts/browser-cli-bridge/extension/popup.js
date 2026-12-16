/* global chrome */
(() => {
  const hostStatusEl = document.getElementById("host-status");
  const cliListEl = document.getElementById("cli-list");
  const originsListEl = document.getElementById("origins-list");

  function setStatusPill(el, ok, labelText, hintText) {
    if (!el) return;
    el.replaceChildren();
    const pill = document.createElement("span");
    pill.className = `pill ${ok ? "ok" : "err"}`;
    pill.textContent = labelText;
    el.append(pill);
    if (hintText) {
      const hint = document.createElement("div");
      hint.className = "muted";
      hint.style.marginTop = "4px";
      hint.textContent = hintText;
      el.append(hint);
    }
  }

  function refresh() {
    chrome.runtime.sendMessage({ type: "popup_get_state" }, (res) => {
      if (chrome.runtime.lastError || !res || !res.ok) {
        setStatusPill(hostStatusEl, false, "Bridge worker unavailable");
        return;
      }

      const health = res.nativeHealth || {};
      setStatusPill(
        hostStatusEl,
        Boolean(health.ok),
        health.ok ? "Native host connected" : "Native host not ready",
        health.ok ? "" : "Run papita-cli-bridge-install to register the host.",
      );

      if (cliListEl) {
        cliListEl.replaceChildren();
        const clis = Array.isArray(health.clis) ? health.clis : [];
        if (clis.length === 0) {
          const empty = document.createElement("div");
          empty.className = "muted";
          empty.textContent = "No CLI probe data yet.";
          cliListEl.append(empty);
        } else {
          const title = document.createElement("strong");
          title.textContent = "Detected local CLIs";
          cliListEl.append(title);
          for (const item of clis) {
            const row = document.createElement("div");
            row.className = "row";
            const code = document.createElement("code");
            code.textContent = String(item.cli ?? "");
            const pill = document.createElement("span");
            pill.className = `pill ${item.ready ? "ok" : "err"}`;
            pill.textContent = item.ready ? "ready" : "disabled/missing";
            row.append(code, pill);
            cliListEl.append(row);
          }
        }
      }

      if (originsListEl) {
        originsListEl.replaceChildren();
        const entries = Object.entries(res.approved || {});
        if (entries.length === 0) {
          originsListEl.textContent = "None approved yet.";
        } else {
          for (const [key, record] of entries) {
            const row = document.createElement("div");
            row.className = "row";
            const label = document.createElement("code");
            const origin = record && typeof record.origin === "string" ? record.origin : key;
            const cli = record && typeof record.cli === "string" ? ` (${record.cli})` : "";
            label.textContent = `${origin}${cli}`;
            const btn = document.createElement("button");
            btn.type = "button";
            btn.textContent = "Revoke";
            btn.addEventListener("click", () => {
              chrome.runtime.sendMessage({ type: "popup_revoke_origin", key }, refresh);
            });
            row.append(label, btn);
            originsListEl.append(row);
          }
        }
      }
    });
  }

  refresh();
})();
