# Agent layer

The goal is development that AI drives but humans stay in charge of: agents do the work, humans
own the decisions that are destructive, irreversible or touch shared environments.

The framework ships an **agent pack** inside `papita-platform` (`papita.agent_pack`). A
consumer repo installs it with one command, and every coding agent working there gets the same
guardrails, per-component guides and pre/post tool hooks.

```bash
papita agents init      # first time: .papita/project.toml + .cursor/AGENTS.md, then sync
papita agents sync      # after a framework upgrade or a project.toml change
papita agents verify    # CI and session start: managed files unchanged, hooks present
papita agents list      # what was detected and enabled, vendor pack versions
papita agents install impeccable   # pinned third-party pack (human approval required)
papita agents remove impeccable
```

## What a consumer agent gets

| Layer | Purpose | Where it lands |
|---|---|---|
| **Guardrails** | Human approval gates, never-do list, verification duty | `.cursor/rules/papita/core/guardrails.mdc` (always applied) |
| **Core rules** | Secrets hygiene, architecture contract, conventions, agent-config layout | `.cursor/rules/papita/core/*.mdc` (always applied) |
| **Stack rules** | Python, migrations, testing, Helm, Next.js BFF, Vite SPA | `.cursor/rules/papita/stack/*.mdc` (attached by file globs) |
| **Component rules** | The binding invariants of each framework component | `.cursor/rules/papita/components/<component>.mdc` (globs + description) |
| **Component guides** | How to use each component: quick start, key APIs, invariants, extension points, verification, common mistakes | `.cursor/skills/papita-framework/references/<component>.md`, indexed by the `papita-framework` skill |
| **Workflow skills** | `pr-description`, `create-issue`, `plan-issue`, `guarded-deploy`; `ui-heuristics` with the `design` component | `.cursor/skills/<skill>/SKILL.md` |
| **Hooks** | Enforce the guardrails before tools run; add follow-up context after edits | `.cursor/hooks/papita_hooks.py` + `.cursor/hooks.json` / `.claude/settings.json` |

Only the components a repo uses are installed. With `components = "auto"`, `sync` detects them
from `import papita.<x>` statements, `@papita/*` dependencies in any `package.json`, charts that
depend on `papita-app-lib`, and GitHub workflows. `core`, `cli` and `release` are always on.

Components: `core`, `web`, `data`, `auth`, `redis`, `crypto`, `plugins`, `ai`, `jobs`, `mcp`,
`testing`, `cli`, `release`, `ci`, `web-core`, `next-bff`, `ui`, `design`, `helm`.

## Hooks

One stdlib-only script (`papita_hooks.py`, Python ≥ 3.12) serves both harnesses; each check is
a pure function with unit tests.

| Check | Cursor event | Claude Code event | Behaviour | On hook failure |
|---|---|---|---|---|
| `read-guard` | `beforeReadFile` | `PreToolUse` `Read` | Denies `.env*` (not examples), `mcp.json`, kubeconfigs, keys and certificates, `*.tfvars`, `*.tfstate`, cloud and registry credential files, `secrets/` | deny |
| `shell-gate` | `beforeShellExecution` | `PreToolUse` `Bash` | **Denies** secret dumps (`cat .env`, `printenv`, `kubectl get secret -o`, `gh auth token`, decrypted parameter reads, `docker compose config`), `curl … \| sh`, `--no-verify`, force pushes without a lease. **Asks** before commits, pushes, tags, GitHub writes, `helm`/`kubectl` mutations, Terraform, Argo CD, migrations, `papita release prepare`, publishing and SSH | ask |
| `mcp-gate` | `beforeMCPExecution` | `PreToolUse` `mcp__.*` | Allows read-verb tools; asks for destructive or write verbs, unknown tools and `confirm: true`. `[agents.mcp] allow_tools` can allow more read tools but never a destructive verb | ask |
| `post-edit` | `postToolUse` (`Write\|Edit\|…`) | `PostToolUse` | Scans the written file for keys, tokens, private IPs, tailnet names and real emails (reports kind and line, never the value) and adds the matching component reminder (migrations, domain layer, routers, workflows, charts, BFF edge, UI, manifests, agent config) | silent |
| `session-start` | `sessionStart` | `SessionStart` | Orients the agent (enabled components, guardrails) and reports agent-pack drift | silent |

Hooks are a safety net, not the boundary: CI repeats the checks (`papita doctor secrets`,
gitleaks, `papita agents verify`), and protected environments gate releases and deploys.

## Ownership and drift

- **Managed** (hashed in `agents.lock.json`, overwritten by `sync`): `.cursor/rules/papita/**`,
  the framework skills, `.cursor/hooks/papita_hooks.py`, `.cursor/CLAUDE.md`.
- **Merged**: the framework's entries in `.cursor/hooks.json` and `.claude/settings.json`;
  other entries (vendor packs, project hooks) are preserved.
- **Project-owned** (never overwritten): `.cursor/AGENTS.md`, `.cursor/rules/project/**`,
  project skills, `.papita/project.toml`, root `CLAUDE.md` (sync only creates it with
  `@.cursor/CLAUDE.md`).
- Claude Code reads the pack through `CLAUDE.md` imports and `.claude/skills/*` symlinks; Codex
  through an `AGENTS.md` symlink (`harnesses = ["codex"]`).

`verify` fails when a managed file is missing or edited, when the framework hooks were removed,
or when the lock was written by another framework version. CODEOWNERS should cover
`.cursor/hooks*`, `.claude/settings.json` and `agents.lock.json`, because hooks run on every
agent action.

## Configuration (`.papita/project.toml`)

```toml
[agents]
harnesses = ["cursor", "claude"]     # cursor, claude, codex
components = "auto"                  # or an explicit list
extra_components = []
exclude_components = []
stack = "auto"

[agents.mcp]
allow_tools = []                     # extra read-only MCP tools, glob patterns

[issues]
prefix = "APP"
domains = ["api", "web", "infra", "docs"]
```

## Vendor packs

Third-party packs are listed in `papita/agent_pack/vendor/packs.toml`, each pinned to a
**standard version**: the newest stable (non-beta) upstream release the framework has
reviewed. They are installed from upstream into the consumer repo, never copied into the
framework repository.

| Pack | Standard | License | Installs (per enabled harness) |
|---|---|---|---|
| Impeccable | 4.13.2 (`skill-v4.13.2`) | Apache-2.0 | `.cursor` / `.claude` skill, five `impeccable-*` review subagents, the design-detector hooks, the upstream LICENSE |

`papita agents install <pack>`:

1. downloads the pinned release archive over HTTPS (redirects must stay HTTPS) or takes a local
   copy with `--archive`, and checks its size and SHA-256 against the pin, plus the SHA-256 of
   the upstream LICENSE fetched from the same tag;
2. extracts only the harness trees the repo uses, refusing absolute paths, `..`, symlinks and
   zip bombs;
3. refuses to overwrite an untracked or locally edited copy unless `--replace` is given;
4. merges the pack's own hook entries next to the framework's and appends its runtime files
   to `.gitignore`;
5. records every file's hash under `vendor` in `agents.lock.json`; `verify` checks them.

A version other than the standard needs an explicit `--version X.Y.Z --sha256 <archive>`
(compare with upstream's `universal.zip.sig.json`). Moving the standard is a framework change:
review the upstream diff (skill, hooks, subagents), update the pin and hashes, and release.

### Impeccable alignment

The `design` component (detected from `@papita/ui`, `@papita/web-core`, React/Vue/Svelte,
`DESIGN.md` or `PRODUCT.md`) installs a rule, a guide that maps Impeccable's workflow onto the
framework, and the `ui-heuristics` skill:

- **Authority order:** guardrails and security → WCAG 2.2 AA → DESIGN.md/PRODUCT.md and the
  human brief → `@papita/ui` and `--papita-*` tokens → Impeccable taste defaults.
- **Mapping:** Impeccable's tokens map to `@papita/web-core/tokens.css`, its components to the
  `@papita/ui` primitives, and its modes to surfaces (product screens are Operate). Copy goes
  through `createI18n`, and live mode runs only against local seed data.
- **Constraints:** the CSP stays strict (no inline scripts, self-hosted fonts); no domain logic
  or real data in the UI; AI output is labelled and needs an explicit accept.
- **Heuristics:** usability (Nielsen, adapted), the WCAG 2.2 AA floor, data-heavy screens,
  security-sensitive UX, AI-assisted features, and craft checks next to the detector. Findings
  are graded blocker, major, minor or polish.
