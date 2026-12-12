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
| Only allowlisted origins are served (config `allowedOrigins`) | `handleBody` |
| Each origin needs consent that expires (default 8 hours, max 24 via the installer) | `hasActiveConsent`, `grantConsent` |
| CLIs come from a fixed table; `claude` runs with `-p --tools "" --no-session-persistence` | `CLI_TABLE` |
| Prompt goes after `--`; the model is `--model=<value>` and must match `^[A-Za-z0-9._:-]{1,64}$` | `CLI_TABLE.claude.buildArgs`, `validateRunRequest` |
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
npx papita-cli-bridge-install --extension-id <32-char-id> --origin https://app.example.com --origin http://localhost:5173
npx papita-cli-bridge-install consent grant https://app.example.com --ttl-hours 8
```

The installer writes:

- `config.json` (the origin allowlist and extra env names) under `$PAPITA_CLI_BRIDGE_HOME` or `~/.config/papita-cli-bridge`;
- `bin/papita-cli-bridge-host`, a launcher with absolute node and entry paths;
- a `com.papita.cli_bridge.json` manifest per browser, with `allowed_origins` set to that one extension id.

Re-running the installer replaces the config with the options you pass. Pass every origin each time.

`--extra-env NAME` forwards one environment variable from the browser's parent environment to the CLI
(for example `ANTHROPIC_API_KEY` for API-key auth). Nothing sensitive is forwarded by default.

To revoke a site: `papita-cli-bridge-install consent revoke <origin>`.

## Protocol

Chrome Native Messaging frames: a 4-byte little-endian length, then UTF-8 JSON.

```json
{ "requestId": "r-1", "origin": "https://app.example.com", "cli": "claude", "model": "sonnet", "prompt": "…" }
```

Responses are `{ "requestId", "ok": true, "output" }` or `{ "requestId", "ok": false, "error": { "code", "message" } }`.

The extension must set `origin` from `sender.origin` (not from the page's message) and must check
`sender.id` itself. The host trusts only what Chrome allows through the manifest's `allowed_origins`.

## Not included yet

- The MV3 extension (content script, background worker, consent popup). This package is the host
  and the policy only. Until the extension exists, the host can be exercised with any Native Messaging
  client that sends the envelope above.
- CLIs other than `claude`. Add an entry to `CLI_TABLE` only after checking its non-agentic flags
  against the installed version's `--help`.
- Windows.

## Development

```sh
pnpm --filter @papita/browser-cli-bridge test
pnpm --filter @papita/browser-cli-bridge build
```

Tests use a fake CLI process, so they never call a model.
