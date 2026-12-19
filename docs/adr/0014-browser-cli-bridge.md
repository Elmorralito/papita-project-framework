# ADR-0014: Hardened browser-to-CLI bridge

**Status:** Accepted (opt-in module)

- **CLIs and opt-in tools:** Only `claude` (`-p --tools "" --strict-mcp-config --output-format text --no-session-persistence`) disables built-in tools and ignores external MCP configs. `codex` (`--ask-for-approval never exec --sandbox read-only --ephemeral --skip-git-repo-check`) and `cursor` (`agent -p --mode=ask --sandbox enabled --output-format text`) can still read local files in read-only/ask mode, so both are disabled unless explicitly added to `enabledClis` (`--enable-cli`). Consent is always keyed per `(origin, cli)` in both host and extension, and `background.js` keeps a persistent `connectNative` port so the per-origin rate limit and sequential execution apply across requests.

## Context

A browser extension plus a Native Messaging host lets a web page reach local AI command-line tools without running a local server, which is the right shape. The usual weaknesses are trusting an origin that the content script reports about itself, matching every localhost port, and passing prompts without a `--` separator, all of which matter because the CLIs it can launch are agentic.

## Decision

The framework version is opt-in and hardens every one of those points:

- **Origin checks:** the origin comes from `sender.origin`, and `sender.id` must equal the extension's own id. Only exact `scheme://host:port` entries from the allowlist are accepted.
- **Consent:** each origin needs consent, which expires (default 8 hours). The popup shows the requesting origin.
- **Argument handling:** prompts go after `--`. Model names must match `^[A-Za-z0-9._:-]{1,64}$`. The CLI table is fixed in code, with tool and agent modes disabled wherever the CLI supports that.
- **Environment:** the child process gets an allowlist (`PATH`, `HOME`, `LANG`, `TERM`, plus the CLI's own config variables, configurable). Everything else is dropped.
- **Limits:** a per-origin rate limit, a 90-second timeout, a 64 KiB output cap, and a 16 KiB prompt cap.
- **Install:** the installer writes the host manifest with `allowed_origins` set to the single extension id and refuses to install as root.
