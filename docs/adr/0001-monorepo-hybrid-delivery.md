# ADR-0001: Monorepo with hybrid delivery

**Status:** Accepted

**Implementation status:** partial. The versioned packages, the reusable workflows, composite actions, Copier template, `examples/` and `reusable-template-drift` exist. Some workflows are planned ([overview](../architecture/overview.md#roadmap-and-status)).

## Context

Apps started from a shared copy of a template drift apart in CI, linters, Helm charts and agent configuration, because copy-paste reuse has no update path. Packages alone would not carry repository plumbing such as pre-commit, CODEOWNERS and agent files.

## Decision

The framework lives in a single repository and ships three things:

1. Versioned packages (Python, TypeScript and a Helm library chart).
2. Reusable `workflow_call` workflows and composite actions.
3. A Copier template that generates an app repository and can update it later with `copier update`. The generated repo pins the framework version.

## Consequences

- One pull request can change a package, the template that uses it and the generated example together. `reusable-template-drift` keeps the example in sync.
- Apps receive updates through dependency bumps, plus `copier update` for plumbing.
- Template code remains editable in each app; `copier update` performs a three-way merge.
- The template has two kinds of files. Plumbing (CI callers, Dockerfiles, chart, deploy scripts, hygiene files) stays on the `copier update` path. Starter code (`backend/src`, `backend/tests`, `frontend/src`, `compose.yaml`, READMEs) is written once and listed in `_skip_if_exists`, so an update never rewrites code the app has changed.
- The `strictness` answer (`strict` or `lite`) selects the quality gates of the generated repository. `lite` drops Trivy, hadolint, the requirements-hash check and the docstring gate, and uses the smaller lint rule set; the secret scan, actions lint, tests, Helm check and the single `CI gate` stay in both.
- `framework_commit` has no default: the generated workflows pin the reusable workflows to it, and a placeholder would break the first CI run.
- `scripts/check-template-matrix.sh` renders the answer sets the committed example does not cover (both frontend profiles, PostgreSQL, Redis, both tenancy modes, `lite`) and checks them offline.
