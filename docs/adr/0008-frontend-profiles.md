# ADR-0008: Two frontend profiles on a shared core

**Status:** Accepted

## Decision

- **Profiles:** `next-bff` (Next.js with a backend-for-frontend that holds the session) and `vite-spa` (a static SPA served by nginx that talks to the API with cookie sessions and CSRF protection).
- **Shared code:** both profiles share three packages:
  - `@papita/web-core`: no dependencies; covers the API client, errors, idempotency, i18n, query keys and CSV safety.
  - `@papita/ui`: React primitives driven by design tokens.
  - `@papita/next-bff`: for the Next.js profile only.
- **Tooling:** a pnpm workspace in the framework, with pnpm in generated apps. Unit tests use Vitest. Types are generated from OpenAPI with a drift check.
- **Data fetching:** TanStack Query in both profiles. The query keys include tenant and principal.
- **Design:** `DESIGN.md` is the source of truth for each app's brand. The framework ships token *roles* only. Impeccable is an optional vendor pack (ADR-0011).

## Consequences

- Apps on npm or `node --test` move to pnpm and Vitest; these are mechanical changes.
- Hand-written HTTP, error and idempotency helpers in apps are replaced by `@papita/web-core`.
