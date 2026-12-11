---
name: create-issue
description: >-
  Draft a GitHub issue (feature, fix, chore, epic or bug) that follows the repository's
  title scheme and issue templates. Use when the user asks to create, file, draft or write an
  issue, ticket, epic or bug report. Drafting only; filing it is a separate approved step.
---

# Create issue

## Inputs

- `.papita/project.toml` `[issues]`: `prefix` (for example `APP`) and allowed `domains`.
- `.github/ISSUE_TEMPLATE/*.md` if present: keep the template's sections and order.
- The next free number: highest `{PREFIX}-{NNN}` in existing issue titles plus one
  (`gh issue list --state all --search "{PREFIX}-" --json title`); if you cannot query
  GitHub, leave `{PREFIX}-NNN` for the human to fill in.

## Title

`{type}/{PREFIX}-{NNN}: [{domain}] Sentence case summary`

- `type` is a Conventional Commit type: `feat`, `fix`, `docs`, `refactor`, `test`, `chore`,
  `ci`, `build`, `perf`, `security`.
- Epics prefix the domain: `[EPIC][api]`.

## Body (when no template exists)

```markdown
## Summary
## Context            <!-- current behaviour, links to code and docs -->
## Tasks / deliverables
- [ ] …
## Acceptance criteria
- [ ] …               <!-- observable and testable -->
## Out of scope
## References
```

Bugs add **Steps to reproduce**, **Expected**, **Actual** and **Environment** (no real hosts,
IPs, emails or tokens; redact logs).

## Filing

Show the draft first. Run `gh issue create` only after the human approves the exact title,
body and labels. Never create new labels without asking.
