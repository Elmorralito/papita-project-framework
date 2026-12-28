# ADR-0011: Agent layer

**Status:** Withdrawn (2026-12). The `papita agents` command, the agent pack and its hooks were
removed from the framework: the hooks timed out under load and, failing closed, blocked or
prompted for routine agent work. Repos keep any agent files they already have as their own.

## Context

Apps built on the framework are developed largely by coding agents (Cursor, Claude Code,
Codex). Without shared instructions, each agent rediscovers the framework, reimplements what
it already provides, and can take destructive or secret-exposing actions. Instructions alone
are not enough: an agent can ignore a rule, so the riskiest actions also need a check before
the tool runs.

## Decision

- **Ship the agent pack inside `papita-platform`** (`papita.agent_pack`), versioned with the
  code it describes. `papita agents init|sync|verify|list` installs it into a repo.
- **Three layers of guidance:** always-applied core rules (guardrails, secrets hygiene,
  architecture, conventions, layout); stack rules attached by file globs; and, per framework
  component, a binding rule plus a guide (quick start, key APIs, invariants, extension points,
  verification, common mistakes) indexed by the `papita-framework` skill. Only the components
  a repo uses are installed (detected or listed in `.papita/project.toml`).
- **Enforcement through hooks:** one stdlib-only script with pure, tested checks, rendered for
  Cursor (`hooks.json`) and Claude Code (`settings.json`). Secret reads are denied; secret
  dumps and guard bypasses are denied; commits, pushes, deploys, cluster and infrastructure
  mutations, migrations, publishing and write-class MCP tools ask a human. Shell commands are
  normalised (wrappers, git global options, quoting, nested shells) before matching. Gates
  fail closed inside the script, including on interpreters older than its Python floor, and
  never approve: an allowed action returns no decision, so the harness's own permission
  prompts still apply. After each edit a hook scans for secrets and adds the component
  reminder.
- **Sync writes only what it owns:** managed paths are a fixed set of prefixes; lock entries
  outside them, paths through symlinked directories and symlinked JSON targets are refused;
  writes are atomic. A project file or foreign symlink already at a managed path is kept and
  reported until the owner adopts it, and the hooks are never wired to a hook script papita
  did not install.
- **`.cursor/` is canonical.** Claude Code reaches it through `CLAUDE.md` imports and skill
  symlinks; Codex through an `AGENTS.md` symlink. Managed files are hashed in
  `agents.lock.json`; `verify` runs in CI and at session start.
- **Human gates:** commits, pushes, deploys, infrastructure writes and edits to CI, deploy or
  hook files require explicit human approval in the same turn. MCP servers built on
  `papita.mcp` additionally enforce tool classes and plan → approve → apply.
- **Vendor packs** (for example Impeccable, Apache-2.0) are pinned to a *standard version*
  (the newest stable upstream release the framework reviewed) by archive and LICENSE SHA-256,
  installed by `papita agents install` from upstream with the LICENSE copied alongside, recorded
  per file in `agents.lock.json`, and never vendored into the framework. `sync` preserves their
  hook entries. Installs are staged and checked before the first write; a pack's writable paths
  and hook marker come from the catalogue, not the lock. A framework-owned `design` component
  aligns Impeccable with the framework (authority order, token and primitive mapping, CSP
  limits) and ships the `ui-heuristics` review skill.

## Consequences

- Upgrading the framework upgrades the guidance; `papita agents sync` is part of the upgrade
  steps and `verify` catches a stale or edited pack.
- Hook checks are heuristics (command patterns, tool-name verbs) and defence in depth, not a
  sandbox: they see the command line, not what a program does once it runs. They reduce risk
  but do not replace CI scanners, protected environments or human review.
- When the harness cannot run the script at all (no `python3`, a timeout), Claude Code lets
  the action through; Cursor's `failClosed` blocks it. The script runs on Python 3.9+, so a
  system `python3` is usually enough; an older one makes every gate ask or deny until a newer
  interpreter is first on `PATH`.
- Guides must track the code: a test requires every component in the manifest to ship a rule
  and a guide.
