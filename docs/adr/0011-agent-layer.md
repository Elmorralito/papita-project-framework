# ADR-0011: Agent layer

**Status:** Accepted

## Decision

- **Instruction files:** `.cursor/` is the canonical location, and the other harnesses (Codex, Copilot) reach it through symlinks. `papita agents sync` regenerates those adapters, along with the hook files rendered from one manifest.
- **Core rules:** guardrails, secrets hygiene, adapters, architecture and conventions are always applied. Stack-specific rule packs are opt-in.
- **Skills:** `pr-description`, `create-issue`, `plan-issue`, `guarded-deploy` and `papita-framework`, parameterized through `.papita/project.yaml`.
- **Vendor packs** such as Impeccable (Apache-2.0):
  - installed by `papita agents install` from an upstream release at a pinned version, with the SHA-256 verified;
  - the upstream LICENSE is copied alongside;
  - per-file hashes are recorded in `agents.lock.json`;
  - never committed to the framework repo;
  - apps decide whether to commit the installed copy (the default is to commit it, with `agents verify` in CI).
- **Human gates:** commits, pushes, deploys, infrastructure writes and edits to CI, deploy or hook files require explicit human approval in the same turn. MCP servers built on `papita.mcp` enforce tool classes and use plan → approve → apply for destructive changes.
