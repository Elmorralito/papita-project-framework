# ADR-0011: Agent layer

**Status:** Accepted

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
  mutations, migrations, publishing and write-class MCP tools ask a human. Gates fail closed.
  After each edit a hook scans for secrets and adds the component reminder.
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
  hook entries. A framework-owned `design` component aligns Impeccable with the framework
  (authority order, token and primitive mapping, CSP limits) and ships the `ui-heuristics`
  review skill.

## Consequences

- Upgrading the framework upgrades the guidance; `papita agents sync` is part of the upgrade
  steps and `verify` catches a stale or edited pack.
- Hook checks are heuristics (command patterns, tool-name verbs). They reduce risk but do not
  replace CI scanners, protected environments or human review.
- Guides must track the code: a test requires every component in the manifest to ship a rule
  and a guide.
