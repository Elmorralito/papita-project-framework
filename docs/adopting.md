# Adopting the framework

There are two paths: generate a new app from the template, or adopt the framework in an
existing app one layer at a time. Either way, pin every artifact to the same release tag
`vX.Y.Z` (ADR-0012).

## New app

```bash
copier copy gh:Elmorralito/papita-project-framework --vcs-ref vX.Y.Z <app-dir>
cd <app-dir>
papita doctor project .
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
| 2. CI | Replace local workflows with callers of the reusable workflows, pinned by SHA | `papita doctor project` reports no workflow findings |
| 3. Agent layer | Run `papita agents init`, review `.papita/project.toml` and `.cursor/AGENTS.md`, commit the generated files and `agents.lock.json` | `papita agents verify` passes in CI |
| 4. Backend core | Use `papita.core` settings guards, the error envelope and structured logging; keep the app's own domain code | error responses match the envelope; architecture tests pass |
| 5. Web layer | Build the app with `create_app`; delete local middleware the framework now provides | health, metrics and security-header tests pass |
| 6. Data layer | Adopt the mixins, unit of work, idempotency and outbox; enable RLS with the migration helpers | `assert_rls_coverage` passes on every tenant-owned table |
| 7. Frontend | Move to `@papita/web-core` and the chosen profile package | the typed-error and CSRF tests pass |
| 8. Deploy | Depend on `papita-app-lib`, move cluster specifics into values overlays, generate hub changes with `papita hub-snippets` | chart lint, policy checks and a preprod sync succeed |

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
