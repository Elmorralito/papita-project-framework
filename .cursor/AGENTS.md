# Agent guide

<!-- Project-owned: `papita agents init` writes this once and never overwrites it. -->

This repository is built on the Papita framework. Framework rules live in
`.cursor/rules/papita/` and are managed by `papita agents sync`; put rules specific to this
project in `.cursor/rules/project/`.

## Identity

- **What this service does:** The papita framework: the shared Python and TypeScript packages, the Copier project template, the Helm library chart and the reusable CI workflows that papita apps build on.
- **Owners / reviewers:** see `.github/CODEOWNERS`
- **Environments:** local and CI only; the framework is consumed by other repositories, not deployed.

## Commands

| Task | Command |
|---|---|
| Install (Python) | `cd packages/python/papita-platform && poetry install` |
| Lint and types (Python) | `cd packages/python/papita-platform && poetry run ruff check . && poetry run mypy src` |
| Tests (Python) | `cd packages/python/papita-platform && poetry run pytest` |
| Install and check (TypeScript) | `pnpm install --frozen-lockfile && pnpm -r typecheck && pnpm -r test` |
| Secret scan | `papita doctor secrets --root .` |
| Agent pack | `papita agents verify --root .` (after a pack change: `papita agents sync --root .`) |

## How to work here

1. Find the framework component involved and read its guide in
   `.cursor/skills/papita-framework/references/` before writing code.
2. Make the smallest change that solves the task; keep the architecture tests green.
3. Run the checks for what you touched and report the command and its result.
4. Stop and ask before commits, pushes, deploys, migrations on shared databases, workflow
   or deploy edits, and any WRITE or DESTRUCTIVE MCP tool.

## Domain invariants

<!-- The rules an agent must never break in this domain, one line each. -->

- Never commit local machine paths, account names, real hosts, private addresses or personal data. Use placeholders such as `example.com`, `192.0.2.0/24` and `<owner>`, and test fixtures that the secret scanner does not match.
- Agent-pack changes start in `packages/python/papita-platform/src/papita/agent_pack/`; run `papita agents sync` and commit the managed files together with `agents.lock.json`.
- Third-party agent packs are installed with `papita agents install <pack>` and never copied into this repository.

## PR checklist

- [ ] Conventional Commit title; scope matches the change
- [ ] Tests added or updated; checks run and reported
- [ ] No secrets, real hosts, IPs or emails in code, docs or fixtures
- [ ] Docs updated where behaviour changed
