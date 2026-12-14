# Agent layer

The goal is development that AI drives but humans stay in charge of: agents do the work, humans
own the decisions that are destructive, irreversible or touch shared environments.

The framework ships an **agent pack** inside `papita-platform` (`papita.agent_pack`). A
consumer repo installs it with one command, and every coding agent working there gets the same
guardrails, per-component guides and pre/post tool hooks.

```bash
papita agents init      # first time: .papita/project.toml + .cursor/AGENTS.md, then sync
papita agents sync      # after a framework upgrade or a project.toml change
papita agents verify    # session start / local check: managed files unchanged, hooks present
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
| **Subagents** | `papita-reviewer` (checks a change against the rules and component invariants) and `papita-guardrail-check` (secrets, local paths, gated actions, guard edits). Both are read-only: read and search tools only, so they report and never edit or run commands | `.cursor/agents/papita-*.md` (readonly) and `.claude/agents/papita-*.md` (tools: Read, Grep, Glob) for the enabled harnesses |
| **MCP template** | One server entry with no secrets, for the Cursor or Claude Code MCP config. Edit the copy in the harness config; reference credentials as environment variables | `.papita/templates/mcp/server.template.json` when the `mcp` component is on |
| **Hooks** | Enforce the guardrails before tools run; add follow-up context after edits | `.cursor/hooks/papita_hooks.py` + `.cursor/hooks.json` / `.claude/settings.json` |

Only the components a repo uses are installed. With `components = "auto"`, `sync` detects them
from `import papita.<x>` statements, `@papita/*` dependencies in any `package.json`, charts that
depend on `papita-app-lib`, and GitHub workflows. `core`, `cli` and `release` are always on.

Components: `core`, `web`, `data`, `auth`, `redis`, `crypto`, `plugins`, `ai`, `jobs`, `mcp`,
`testing`, `cli`, `release`, `ci`, `web-core`, `next-bff`, `ui`, `design`, `helm`.

## Hooks

One stdlib-only script (`papita_hooks.py`, Python ≥ 3.9, so a system `python3` is usually
enough) serves both harnesses; each check is a pure function with unit tests.

| Check | Cursor event | Claude Code event | Behaviour | On hook failure |
|---|---|---|---|---|
| `read-guard` | `beforeReadFile` | `PreToolUse` `Read\|Grep\|Glob\|NotebookRead` | Denies `.env*` (not examples), `.envrc`, `mcp.json`, kubeconfigs, keys and certificates, `*.tfvars`, `*.tfstate`, cloud, registry and package-manager credential files (`.npmrc`, `.yarnrc.yml`, `.vault-token`, `.terraformrc`, `application_default_credentials.json`), `.htpasswd`, `secrets.{yaml,yml,json}`, `secrets/`, anything under `.ssh/` or `.gnupg/`, `gh/hosts.yml`, private keys named `id_<type>*` (not `.pub`), tfstate backups, and `/proc/*/environ`. Backup, editor-swap and numbered copies of these (`.bak`, `~`, `.orig`, `.old`, `.swp`, `.1`) count too. Symlinks are resolved first; a Grep or Glob over a secret path or glob, or a Glob pattern that names secret files (`.env*`, `**/*.pem`), is denied | deny |
| `shell-gate` | `beforeShellExecution` | `PreToolUse` `Bash` | Each command is tokenised and normalised first: `$'…'` strings are decoded, brace expansions (`{a,b}`, `{1..3}`; one too large to expand is checked as a `*` glob) and variables the command itself assigns (`F=.env; cat $F`, `for f in a b`) are expanded, `sudo`/`env`/`command`/`nohup`/`time`/`timeout`/`xargs` and similar wrappers, git global options (`-C`, `-c`, `--git-dir`) and full paths are stripped, quotes removed, and `sh -c`, `eval`, `$(…)`, `find -exec`, here-strings and literal text piped into a shell (`echo … \| sh`) are checked as commands. So are the commands runners and containers start: `uv run`/`uvx`, `poetry`/`pipenv`/`hatch`/`pdm`/`rye run`, `npx`, `npm exec`, `pnpm exec\|dlx`, `yarn exec\|dlx`, `bunx`, and `docker`/`podman` `exec`/`run` or `docker compose`/`docker-compose`/`podman compose` `exec`/`run` (their options and the container, service or image name are skipped). Here-document bodies (`<<`, `<<-`, quoted or not) are data, unless they feed a shell or interpreter (`bash <<EOF`, `cat <<EOF \| sh`) or an unquoted body holds `$(…)`. Inline interpreter code (`python3 -c`, `node -e/-p`, `perl -e`, `ruby -e`, and text piped, here-stringed or here-documented into one) and `sed`/`awk` programs are scanned for secret file names and environment APIs (`os.environ`, `getenv`, `process.env`, `ENV[`). **Denies** naming a secret file as an operand, redirect or inline-code token of any command except write and metadata verbs (`ls`, `touch`, `chmod`, `test`, `echo … >>`, the destination of `cp`/`mv`, an `--env-file` that `docker compose`, `docker run` or `uv run` only loads), including `dd if=`, `git show REV:path`, `scp host:path`, globs that match a secret, and `ln` to a secret. The search pattern of `grep`/`rg`/`ag`/`git grep` is not a file operand, and `process.env`, `import.meta.env`, `Deno.env` and `Bun.env` are not file names. Also denies environment dumps (bare `printenv`, `env`, `export`, `declare -p`, `set`, `printenv`/`declare -p` of anything but plain settings such as `PATH` or `HOME`, `compgen -v`, `/proc/*/environ`, interpreter env APIs, `echo`/`printf`/here-strings of `$*TOKEN*`, `$*PAT*`, `$*AUTH*`-style variables) and credential dumps (`kubectl get` of a Secret with `-o yaml\|json\|jsonpath\|template` in any order, `secret/name` or comma lists included; `terraform`/`tofu output` and `state pull`, `helm get values\|all`, `gh auth token`, `gh auth status -t`, `git credential fill`, decrypted parameter reads, `docker compose config` unless it only lists names with `--services`, `--volumes`, `--profiles`, `--images`, `--networks` or `--hash`); recursive `rm` of `/`, `~` or `$HOME`; downloads piped or substituted into an interpreter; hook bypasses (`--no-verify`, `commit -n`, `core.hooksPath` overrides); force pushes without a lease, including `+refspec`. **Asks** before commits, pushes, tags, GitHub writes (PR and issue changes, `gh release create\|edit\|delete\|upload`, `gh repo create\|delete\|edit\|rename\|archive\|fork\|sync`, deploy keys, reviews and comments, `gh workflow run\|enable\|disable`, `gh secret`/`gh variable` changes, `gh api` with a write method or fields), defining git aliases (`-c alias.*`, `git config alias.*`), `helm`/`kubectl` mutations, `helm get manifest\|hooks`, Terraform, Argo CD, migrations, `papita release prepare`, publishing, SSH and remote `rsync`, setting `core.hooksPath`, content verbs whose file operand is picked at run time (`… \| xargs cat`, `find -exec cat` without a non-secret `-name` filter, `cat "$(…)"`, a `$VAR` the command never assigns a literal value, loop and `read` variables included), recursive `grep` without a non-secret `--include` when a bounded walk of its targets (2000 entries, skipping `.git`, `node_modules`, `.venv`, `__pycache__`, `dist`, `build`, symlinks not followed) finds a secret file, hits the bound or leaves the repo, `grep -R` over a tree holding a symlink, `rg --hidden`/`-uu` without a type or include glob, and commands longer than 64 KB | ask |
| `mcp-gate` | `beforeMCPExecution` | `PreToolUse` `mcp__.*` | Matches verbs on the tool name after the `mcp__<server>__` prefix. Asks when any destructive or write verb appears anywhere in the name (`run_query`, `get_or_create_user`, `rotate_keys`), for unknown tools and for `confirm: true`; allows a tool only when its name starts with a read verb, optionally after one namespace word (`list_nodes`, `infra_list_nodes`). `[agents.mcp] allow_tools` can allow more tools but never one whose name contains a write or destructive verb; on Python older than 3.11 (no `tomllib`) the allowlist is not applied, so those tools ask | ask |
| `post-edit` | `postToolUse` (`Write\|Edit\|…`) | `PostToolUse` `Write\|Edit\|MultiEdit\|NotebookEdit` | Scans the written file for keys (including PGP private key blocks), tokens (GitHub classic and fine-grained, `sk-`, `AIza`, `glpat-`, `npm_`, chat-platform, JWTs), long `Bearer` tokens, passwords in URLs (`scheme://user:pass@host`), quoted, YAML or `KEY=value` credential values that are not placeholders, type annotations or code references, private IPs (not version strings), tailnet names and real emails (lookalike domains count; `git@host:` remotes do not). It reports kind and line, never the value, and adds the matching component reminder (migrations, domain layer, routers, workflows, charts, BFF edge, UI, manifests, agent config) | silent |
| `session-start` | `sessionStart` | `SessionStart` | Orients the agent (enabled components, guardrails) and reports agent-pack drift | silent |

The hooks never approve anything: an allowed action produces an empty response (`{}`), so the
harness's own permission rules and prompts still apply. A gate that cannot decide (malformed
event, missing command or tool name, shells nested too deeply, an internal error, or `python3`
older than 3.9) returns its fail-closed decision from the table. Failures outside the script
are up to the harness: Cursor entries set `failClosed: true`, while Claude Code treats a hook
that crashes, times out or cannot start (no `python3`) as non-blocking. Claude Code commands
run the script through `"$CLAUDE_PROJECT_DIR"` so they work from any subdirectory; the script
also falls back to the repo it is installed in when `--root` is missing.

Hooks are defence in depth, not a sandbox. The shell gate reads the command line, not what
programs do once they run: a script file, a compiled tool, a test, or code that assembles a
file name at run time can still open a secret, and the gate cannot follow it. It asks when a
content verb's file operand is visibly picked at run time (`xargs`, `find -exec`, `$(…)`, a
variable the command never assigns), and denies only what the command line itself shows.
Keep real secrets out of the agent's working tree where you can, and rely on CI repeating the
checks (`papita doctor secrets`, gitleaks, `papita agents verify`) and on protected
environments that gate releases and deploys.

## Ownership and drift

- **Managed** (hashed in `agents.lock.json`, overwritten by `sync`): `.cursor/rules/papita/**`,
  the framework skills, `.cursor/agents/papita-*.md`, `.claude/agents/papita-*.md`,
  `.papita/templates/mcp/`, `.cursor/hooks/papita_hooks.py`, `.cursor/CLAUDE.md`. Vendor subagents
  (`impeccable-*`) share the folders but are outside these prefixes, so `sync` never touches them.
- **Merged**: the framework's entries in `.cursor/hooks.json` and `.claude/settings.json`;
  other entries (vendor packs, project hooks) are preserved. In Claude Code groups the
  framework's hooks are filtered one by one, so a project hook that shares a group survives.
- **Project-owned** (never overwritten): `.cursor/AGENTS.md`, `.cursor/rules/project/**`,
  project skills, `.papita/project.toml`, root `CLAUDE.md` (sync only creates it with
  `@.cursor/CLAUDE.md`). A file that already sits at a managed path but was not installed by
  papita is also left alone: `sync` notes it, records it under `unadopted` in the lock and
  `verify` reports it until you either move it or re-run with adopt
  (`papita agents sync --adopt`), which replaces it with the framework copy. The same holds
  for a symlink papita did not create at `.claude/skills/<skill>` or `AGENTS.md`; a plain file
  or directory there (a project's own `AGENTS.md`, say) is never replaced, even with adopt, and
  `verify` reports it until you move it away. The hook
  script is the exception: when a project file sits at `.cursor/hooks/papita_hooks.py` and
  Cursor or Claude Code is enabled, `sync` stops with an error instead of wiring the hooks to
  a script the framework did not ship.
- Claude Code reads the pack through `CLAUDE.md` imports and `.claude/skills/*` symlinks; Codex
  through an `AGENTS.md` symlink (`harnesses = ["codex"]`).
- Skills the pack no longer ships are listed under `[core] retired_skills` in the manifest, so
  `sync` can still delete their unmodified files (and their `.claude/skills/` link) from a repo.

`sync` writes and deletes only under the managed paths above. A lock entry that is absolute,
contains `..`, resolves outside the repo or falls outside those paths stops the run with an
error, and so does a symlinked directory on the way to a managed file. Files are written
through a temporary file and an atomic rename, so a symlink at a managed path is replaced
rather than written through; the hooks and settings JSON files are never written through a
symlink. The hooks and settings JSON files are read and validated, and the symlinks `sync`
would create or remove (`.claude/skills/<skill>`, retired skill links, `AGENTS.md`) are checked
for symlinked parent directories, before any managed file is written, so JSON or TOML with the
wrong shape (for example `hooks` as a list) or a symlinked `.claude/skills` stops the run with
an error, not a traceback, and leaves the repo untouched. The one accepted case is
`.claude/skills` itself linking to `../.cursor/skills` inside the repo: the whole skills folder
is then already shared, and `sync` skips the per-skill links.

`verify` fails when a managed file is missing or edited, when a project file occupies a managed
path, when the framework's hook entries were removed or differ from the pack (a dropped
`failClosed`, a narrowed matcher, a changed command), or when the lock was written by another
framework version. CODEOWNERS should cover `.cursor/hooks*`, `.claude/settings.json` and
`agents.lock.json`, because hooks run on every agent action.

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
2. extracts only the harness trees the repo uses into a staging directory, refusing absolute
   paths, `..`, symlinks and zip bombs, and parses the pack's hook files;
3. checks every destination before touching the repo: an untracked or locally edited copy needs
   `--replace`, and a symlinked file, directory or hooks file is refused even with `--replace`;
4. only then writes each file atomically, merges the pack's own hook entries next to the
   framework's and appends its runtime files to `.gitignore`;
5. records every file's hash under `vendor` in `agents.lock.json`; `verify` checks them.

A pack may only write or delete under the `include` paths and LICENSE targets its catalogue
entry declares, so a tampered lock cannot make `install --replace` or `remove --force` touch
other files. The hook marker used to recognise and strip a pack's hook entries comes from the
catalogue, never from the lock, must be non-empty, and never matches the framework's own hook
entries. Any failure (download, hash, archive, JSON shape) is reported as an error. A failure
while validating (before step 4) installs nothing; once writing starts, each file is replaced
atomically, so an I/O error part-way leaves complete files, never partial ones.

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
