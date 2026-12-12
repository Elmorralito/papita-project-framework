---
name: plan-issue
description: >-
  Produce an implementation plan for an existing issue: readiness, dependencies, risks, a
  step-by-step plan mapped to framework components, and a verification plan, reviewed from
  architect, product and domain-expert angles. Use when the user asks to plan, scope,
  estimate or assess an issue or epic. Produces a plan only; no code changes.
---

# Plan issue

## Steps

1. **Read the issue** (`gh issue view <n> --comments`) and its parent epic if any. Restate the
   goal and acceptance criteria in your own words.
2. **Inspect the code** the issue touches. Record the current state with file paths.
3. **Map to components.** For each part of the work, name the framework component and read
   its guide in `.cursor/skills/papita-framework/references/`. Note where an extension point
   is needed and where the framework already covers the need.
4. **Readiness (go / no-go).** Blocking dependencies, missing decisions, missing access or
   environments. If any blocker is open, the answer is *no-go* with what unblocks it.
5. **Plan.** Ordered, reviewable steps (one PR each where possible), each with files,
   tests and the checks to run. Migrations follow expand/contract; deploys go through the
   `guarded-deploy` skill.
6. **Risk register.** Security (tenancy, auth, secrets, injection), data (migrations,
   backfills), operations (rollout, rollback, alerts) and AI (advisory-only, cost, prompt
   injection). Each with likelihood, impact and mitigation.
7. **Review from three angles** (use subagents if available, otherwise sections):
   - *Architect*: layering, contracts, framework fit, simpler alternatives.
   - *Product / business analyst*: acceptance criteria coverage, scope creep, user impact.
   - *Domain expert*: invariants from `.cursor/AGENTS.md`, edge cases, data correctness.
8. **Output** a single Markdown plan: summary, go/no-go, steps, risks, verification,
   open questions for the human.

## Do not

- Edit code, issues or labels; planning is read-only unless the human asks for more.
- Hide uncertainty: list assumptions explicitly.
