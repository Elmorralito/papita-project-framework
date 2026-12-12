# Adopting the framework

There are two paths: generate a new app from the template, or adopt the framework in an
existing app one layer at a time. Either way, pin every artifact to the same release tag
`vX.Y.Z` (ADR-0012).

This page is the summary. The step-by-step guides are in [`guides/`](guides/README.md):
[adopt in an existing repository](guides/adopt-existing-repo.md),
[start a new project](guides/new-project.md),
[update to a new release](guides/updating.md) and
[extend and customise](guides/extending.md).

## New app

> **Status: planned.** The Copier template is not built yet, so the commands below do not work today. Until it ships, start a new app the same way as an existing one: follow the table below from an empty repository.

```bash
copier copy gh:Elmorralito/papita-project-framework --vcs-ref vX.Y.Z <app-dir>
cd <app-dir>
papita doctor project --root .
papita agents verify
```

The template asks for the app name, tenancy mode, frontend profile and the optional
modules. The generated repo already calls the reusable workflows, ships the Helm values
skeleton and installs the agent layer. Run `copier update --vcs-ref <new-tag>` to upgrade.

## Existing app

Adopt in this order. Each step is a separate pull request, leaves the app releasable, and
can stop there.

| Step | Change | Done when |
|---|---|---|
| 1. Hygiene | `.gitignore` covers env files; `.env.example` holds names only; remove tracked env files and rotate anything they ever contained | `papita doctor secrets` and gitleaks are clean |
| 2. CI | Copy `ci.yml` from the [example caller set](../examples/github-workflows/README.md), pin the framework SHA, and require its `CI gate` check; then replace the release and deploy workflows with `release.yml` and `deploy.yml` (env branches `release/<env>`, GitHub Environments with prod reviewers, App token, Argo CD tokens as environment secrets). Run the new CI next to the old one until it is green | `CI gate` is the only required check; `papita doctor project` reports no workflow findings |
| 3. Agent layer | Run `papita agents init`, review `.papita/project.toml` and `.cursor/AGENTS.md`, commit the generated files and `agents.lock.json` | `papita agents verify` passes in CI |
| 4. Backend core | Use `papita.core` settings guards, the error envelope and structured logging; keep the app's own domain code | error responses match the envelope; architecture tests pass |
| 5. Web layer | Build the app with `create_app`; delete local middleware the framework now provides | health, metrics and security-header tests pass |
| 6. Data layer | Adopt the mixins, unit of work, idempotency and outbox; enable RLS with the migration helpers | `assert_rls_coverage` passes on every tenant-owned table |
| 7. Frontend | Move to `@papita/web-core` and the chosen profile package | the typed-error and CSRF tests pass |
| 8. Deploy | Depend on `papita-app-lib` (a `file://` dependency on a checkout at the tag until OCI publishing ships, see the [chart README](../charts/papita-app-lib/README.md#usage)), move cluster specifics into values overlays, generate GitOps repository changes with `papita hub-snippets` | chart lint, policy checks and a preprod sync succeed |

### Tips

- Steps 4 to 6 touch request handling and data access, so run the full test suite and a
  preprod deploy after each one.
- For RLS, add the policies first with the app connecting as the table owner, then switch
  the runtime role to the `NOBYPASSRLS` app role in a separate deploy so it can be rolled
  back on its own.
- Keep domain errors in the app and register them with `ErrorRegistry`. Do not move
  business rules into the framework.
- Raise any gap that would force a fork as a framework issue and add an extension point
  for it. Do not patch vendored copies.
