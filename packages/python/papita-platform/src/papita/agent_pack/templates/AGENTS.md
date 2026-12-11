# Agent guide

<!-- Project-owned: `papita agents init` writes this once and never overwrites it. -->

This repository is built on the Papita framework. Framework rules live in
`.cursor/rules/papita/` and are managed by `papita agents sync`; put rules specific to this
project in `.cursor/rules/project/`.

## Identity

- **What this service does:** <one or two sentences>
- **Owners / reviewers:** <team or people>
- **Environments:** local, ci, preprod, prod

## Commands

| Task | Command |
|---|---|
| Install | `poetry install` / `pnpm install --frozen-lockfile` |
| Lint and types | `poetry run ruff check . && poetry run mypy src` |
| Tests | `poetry run coverage run -m pytest && poetry run coverage report` |
| Web checks | `pnpm -r typecheck && pnpm -r test` |
| Platform checks | `papita doctor secrets && papita doctor project && papita versions check` |
| Agent pack | `papita agents verify` (after framework upgrades: `papita agents sync`) |

## How to work here

1. Find the framework component involved and read its guide in
   `.cursor/skills/papita-framework/references/` before writing code.
2. Make the smallest change that solves the task; keep the architecture tests green.
3. Run the checks for what you touched and report the command and its result.
4. Stop and ask before commits, pushes, deploys, migrations on shared databases, workflow
   or deploy edits, and any WRITE or DESTRUCTIVE MCP tool.

## Domain invariants

<!-- The rules an agent must never break in this domain, one line each. -->

- <invariant>

## PR checklist

- [ ] Conventional Commit title; scope matches the change
- [ ] Tests added or updated; checks run and reported
- [ ] No secrets, real hosts, IPs or emails in code, docs or fixtures
- [ ] Docs updated where behaviour changed
