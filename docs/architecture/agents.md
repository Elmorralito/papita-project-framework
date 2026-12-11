# Agent layer

The goal is development that AI drives but humans stay in charge of: agents do the work, humans own the decisions that are destructive, irreversible or touch production.

## File set (generated into every app)

```
.cursor/
  AGENTS.md                 # canonical guide: identity, stack, commands, invariants, guardrails, PR checklist, skills index
  CLAUDE.md                 # thin adapter → AGENTS.md
  README.md                 # layout index
  rules/
    core/                   # always applied
      guardrails.mdc        # human-in-the-loop gates, no commits unless asked, no secrets, no prod
      secrets-hygiene.mdc   # never read .env/mcp.json/kubeconfig; placeholders only; redaction
      adapters.mdc          # edit only .cursor/, regenerate the adapters with `papita agents sync`
      architecture.mdc      # hexagonal rules + the architecture tests must stay green
      conventions.mdc       # Conventional Commits, issue/PR title scheme, skip-label policy
    stack/                  # opt-in packs: python.mdc, migrations.mdc, testing.mdc, web-next.mdc, web-vite.mdc, helm.mdc
    project/                # app-owned (e.g. "change the receipt parser only when…")
  skills/
    pr-description/  create-issue/  plan-issue/  guarded-deploy/  papita-framework/
  agents/                   # subagents (vendor packs add theirs at install time)
  hooks.json                # generated from agents/hooks.manifest.yaml
.agents/ → symlinks to .cursor/ (Codex)        .github/.agents/ → symlinks (Copilot)
agents.lock.json            # vendor skills: source, version, sha256 of every file
```

## Guardrails (`rules/core/guardrails.mdc`)

1. **Human approval required** before:
   - any `git commit`, `git push`, PR merge, tag or release;
   - any deploy, `helm`/`kubectl` mutation, or Argo sync;
   - any MCP tool classed WRITE or DESTRUCTIVE;
   - any database migration against a non-local environment;
   - deleting files outside the task scope;
   - editing `.github/workflows/`, `deploy/`, `.papita/`, `hooks.json` or `agents.lock.json`.
2. **Never** read or print `.env*` (except `.env.example`), `mcp.json`, kubeconfigs, `*.tfvars`, `*.tfstate`, keys or tokens. Never write real IPs, hostnames, tailnet names, emails or account IDs into files; use `<PLACEHOLDER>`.
3. **AI output is advisory.** Code must not let a model result finalize a business action without a human or rule-based confirmation (`papita.ai.AdvisoryResult`).
4. **Scope:** minimal diffs, no drive-by refactors, and the architecture tests and `papita doctor` stay green.
5. **Verification:** run the relevant checks and report command and result; do not claim success without evidence.
6. **Infrastructure changes** follow plan → human TTY approval → apply bound to the digest → verify → confirm or auto-rollback (the `papita.mcp` pattern).

## Skills shipped

| Skill | Purpose |
|---|---|
| `pr-description` | Drafts a PR body from the whole branch history and the repo's PR template; redacts secrets |
| `create-issue` | Drafts issues that follow the title scheme; repo slug, prefix and labels come from `.papita/project.toml` |
| `plan-issue` | Go/no-go, dependency readiness, risk register, Architect → PM/BA → SME subagent review; produces a plan only |
| `guarded-deploy` | `disable-model-invocation: true`; wraps `deploy/scripts/papita-deploy.sh` for non-production environments |
| `papita-framework` | How to use the framework packages, extension points and `papita doctor` |

## Vendor packs (installed, never vendored)

`papita agents install impeccable` resolves the version pinned in `agents/vendor-packs.yaml`, downloads the upstream release archive, verifies its SHA-256, and copies it into `.cursor/skills/impeccable` together with upstream's LICENSE. It then records per-file hashes in `agents.lock.json` and regenerates `hooks.json` with the impeccable `postToolUse` hook.

`papita agents verify` re-hashes the files, and CI fails if anything drifted. CODEOWNERS protects the launcher paths, because those scripts run after every agent edit.

## Hooks manifest

`agents/hooks.manifest.yaml` is the single source. `papita agents sync` renders it into `.cursor/hooks.json`, `.codex/hooks.json` and `.github/hooks/*.json`. Every hook command:

- is guarded with `[ -x path ] ||` so a fresh clone without the vendor pack stays quiet;
- has a timeout;
- is listed in CODEOWNERS.

The framework ships these core hooks:

- `sessionStart`: `papita agents verify --quiet`, which warns on drift.
- `postToolUse` matching Write/Edit: `papita doctor secrets --changed`. It warns, and blocks only when it finds a private key.
