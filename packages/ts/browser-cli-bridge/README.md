# @papita/browser-cli-bridge

The host side of the opt-in browser-to-CLI bridge described in [ADR-0014](../../../docs/adr/0014-browser-cli-bridge.md).
A browser extension can ask this stdlib-only Native Messaging host to run an allowlisted AI CLI in
non-agentic mode and return its text output.

- **Zero runtime dependencies.** Node 22.12+ only, using built-in modules (`node:child_process`, `node:fs`, `node:os`).
- **Linux and macOS.** Windows is not supported by the installer.
- **Opt-in.** Nothing is installed or allowed until the operator runs the installer and grants consent.

## What is enforced

| Rule | Where |
| --- | --- |
| Origin is exact `scheme://host[:port]`; wildcards, paths, credentials and default-port spellings are rejected | `normalizeOrigin` |
| Only allowlisted origins and operator-enabled CLIs (`enabledClis`, default `["claude"]`) are served | `handleBody`, `loadConfig` |
| Each `(origin, cli)` pair needs consent that expires (default 8 hours, max 24 via the installer) | `hasActiveConsent`, `grantConsent`, `shared.js` |
| CLIs come from a fixed table: `claude` (`-p --tools "" --strict-mcp-config --no-session-persistence`, no tools/MCP), plus opt-in `codex` (`--ask-for-approval never exec --sandbox read-only --ephemeral`) and opt-in `cursor` (`agent -p --mode=ask --sandbox enabled`) which can read local files in read-only mode | `CLI_TABLE` |
| Prompt goes after `--`; the model is `--model=<value>` and must match `^[A-Za-z0-9._:-]{1,64}$` | `CLI_TABLE.*.buildArgs`, `validateRunRequest` |
| Child environment is an allowlist (`PATH`, `HOME`, `LANG`, `TERM`, the CLI's config names, operator extras) | `buildChildEnv` |
| No shell; cwd is an empty owner-only run directory | `runCli` |
| 90-second timeout, 64 KiB output cap, 16 KiB prompt cap, 128 KiB inbound frame cap | `LIMITS` |
| 10 runs per origin per minute | `createRateLimiter` |
| Stderr and error details never reach the browser; errors are fixed codes and messages | `HOST_ERROR_MESSAGES` |
| Installer and host refuse to run as root | `main` in `install.ts`, `native-host.ts` |
| Config, consent and launcher files are owner-only; a config or consent file writable by group or others is ignored (fail closed) | `store.ts`, `install.ts` |

## Install

Get the extension id from `chrome://extensions` (32 letters a to p), then:

```sh
pnpm add -D "@papita/browser-cli-bridge@github:Elmorralito/papita-project-framework#vX.Y.Z&path:/packages/ts/browser-cli-bridge"
npx papita-cli-bridge-install --extension-id <32-char-id> --origin http://localhost:5173 --origin http://127.0.0.1:5173
npx papita-cli-bridge-install consent grant http://localhost:5173 --ttl-hours 8
```

(Any other allowlisted origin such as `https://app.example.com` also requires matching `content_scripts.matches` in the extension manifest.)

The installer writes:

- `config.json` (the origin allowlist and extra env names) under `$PAPITA_CLI_BRIDGE_HOME` or `~/.config/papita-cli-bridge`;
- `bin/papita-cli-bridge-host`, a launcher with absolute node and entry paths;
- a `com.papita.cli_bridge.json` manifest per browser, with `allowed_origins` set to that one extension id.

Re-running the installer replaces the config with the options you pass. Pass every origin each time.

`--enable-cli <claude|codex|cursor>` opts in additional CLIs beyond `claude` (repeatable). `codex` and `cursor` are disabled by default.

`--extra-env NAME` forwards one environment variable from the browser's parent environment to the CLI
(for example `ANTHROPIC_API_KEY` for API-key auth). Nothing sensitive is forwarded by default.

To grant or revoke consent for a specific CLI: `papita-cli-bridge-install consent grant <origin> [--cli claude|codex|cursor] --ttl-hours 8` and `papita-cli-bridge-install consent revoke <origin> [--cli claude|codex|cursor]`.

## Protocol

Chrome Native Messaging frames: a 4-byte little-endian length, then UTF-8 JSON.

Run request (`action: "run"` optional):

```json
{ "requestId": "r-1", "origin": "https://app.example.com", "cli": "claude", "model": "sonnet", "prompt": "…" }
```

Responses are `{ "requestId", "ok": true, "output" }` or `{ "requestId", "ok": false, "error": { "code", "message" } }`.

Health probe:

```json
{ "action": "health", "requestId": "h-1" }
```

Responses are `{ "requestId": "h-1", "ok": true, "clis": [{ "cli": "claude", "ready": true }, …] }`.

The MV3 extension lives under `extension/` (`manifest.json`, `content.js`, `background.js`, `shared.js`, `consent.html`, `consent.js`, `popup.html`, `popup.js`). It enforces `sender.id === chrome.runtime.id`, derives `origin` solely from `sender.origin` / `sender.tab.url` (never from page or content-script message bodies), gates internal popup/consent actions on extension-owned senders, and asks for explicit user risk acknowledgement. An approval is stored in the extension only after the native host records it with `consent_grant` (so the operator allowlist and `enabledClis` still apply); a revoke is applied to the host first. Page requests ignore any `forcePrompt` flag, and a denial starts a 60-second per-origin cooldown (in-memory, so it resets if the service worker restarts).

## Not included

- Unverified CLIs without documented non-agentic/sandbox flags. Add an entry to `CLI_TABLE` only after checking its flags against the installed version's `--help` or vendor reference.
- Windows.

## Development

```sh
pnpm --filter @papita/browser-cli-bridge test
pnpm --filter @papita/browser-cli-bridge build
```

Tests use a fake CLI process, so they never call a model.
