# Design and UX (Impeccable-aligned)

Install the standard design pack with `papita agents install impeccable` (human approval
required: it adds third-party hook code). The framework pins Impeccable's newest **stable**
release, verifies the archive and its Apache-2.0 LICENSE by SHA-256, and records every file in
`agents.lock.json`. This guide says how Impeccable's workflow maps onto the framework so its
output stays shippable here; the `ui-heuristics` skill is the review checklist.

## Use it for

- Designing, critiquing, polishing or hardening any UI surface built on `@papita/ui`,
  `@papita/web-core` and the app's own components.
- Keeping `DESIGN.md` (visual system) and `PRODUCT.md` (users, brand, principles) as the
  design source of truth that both humans and Impeccable read.
- Catching mechanical UI defects on every edit through Impeccable's detector hook.

## Order of authority

When guidance conflicts, the higher item wins:

1. Guardrails and security rules (secrets, CSP, no domain logic in the browser).
2. Accessibility: WCAG 2.2 AA and the `ui-heuristics` floor.
3. The project's `DESIGN.md` / `PRODUCT.md` and an explicit human brief.
4. Framework primitives and tokens (`@papita/ui`, `--papita-*`).
5. Impeccable's craft guidance and taste defaults.

## Alignment

| Impeccable concept | In a Papita app |
|---|---|
| `impeccable context` / `init` (PRODUCT.md, DESIGN.md) | Commit both at the repo root (or the web app root). DESIGN.md names the `--papita-*` tokens the app overrides; it never contains secrets, customer data or real people |
| Design tokens | `@papita/web-core/tokens.css` custom properties: color roles (`--papita-ground`, `--papita-surface`, `--papita-ink`, `--papita-ink-muted`, `--papita-line`, `--papita-accent`, `--papita-ok`, `--papita-warn`, `--papita-block`, `--papita-info` and `-soft` / `-ink` variants), spacing `--papita-space-0..7`, type `--papita-font-*`, radius, shadow, motion (`--papita-duration*`, `--papita-easing`), focus (`--papita-focus*`) and target size (`--papita-target-min`). Re-theme by overriding these in the app's stylesheet, not by hard-coding values |
| Component vocabulary | `@papita/ui`: `Button`, `IconButton`, `Input`, `FormField`, `Dialog`, `StatusNotice`, `FocusAlert`, `ErrorPanel`, `ErrorBoundary`, `useTablePreferences`, `DataTable`, `NumberCellInput`, `CalculatedCell`, `TableColumnsMenu`, `TablePagination`. Extend by composition or a project component that uses the same tokens; do not fork the primitives |
| Modes | Product screens are **Operate** (precision, scanability, known patterns); docs and help are **Read**; marketing pages are **Persuade**. Most Papita surfaces are Operate: restraint over spectacle |
| Copy (`clarify`) | User-facing strings go through `@papita/web-core` `createI18n` catalogs; errors map from `ApiError` codes to messages, never raw server text |
| `harden` (edge cases) | Loading, empty, error, offline, rate-limited (`Retry-After`), permission-denied and long-content states exist for every data view; unsafe actions use idempotency keys and disable double submit |
| `animate` / `delight` | Use the motion tokens; everything respects `prefers-reduced-motion` (tokens already collapse durations) |
| `colorize` / dark mode | Change role tokens; `tokens.css` already ships a `prefers-color-scheme: dark` palette. Check contrast in both schemes |
| `typeset` / fonts | Self-host fonts (CSP `font-src 'self'`); a new font host requires `extraFontSrc` in the BFF CSP and a privacy review |
| `live` mode / screenshots | Only against a local dev server with seed data; never point it at preprod or prod, never capture real user data |
| Detector hook | Runs after UI edits next to the framework's `post-edit` hook. Fix real findings; ignores need the narrowest scope and a named reason |
| Review subagents (finish, motion, documenter) | Use for larger UI changes; their findings go in the PR's verification section |

## Framework constraints Impeccable output must respect

- **CSP:** no inline `<script>`, no `eval`, no `'unsafe-inline'` in `script-src`; styles come
  from stylesheets or the nonce (`buildCsp`). Prefer classes and tokens over `style=""`; the
  `allowInlineStyleAttributes` escape hatch is a reviewed exception.
- **Third-party assets:** images, fonts and scripts load from `'self'` unless the CSP is
  extended on purpose; no CDN snippets, trackers or remote embeds pasted into components.
- **No domain logic in UI:** components render API data; rules and calculations stay in the API.
- **Secrets and data:** no tokens, keys or real customer data in mocks, fixtures, screenshots,
  DESIGN.md or Storybook stories; use generated or placeholder data.
- **AI surfaces:** AI-produced content is labelled as a suggestion and needs an explicit accept
  action (the API's `AdvisoryResult` flow); never auto-apply it.

## Verify

```bash
pnpm -r typecheck && pnpm -r test
.cursor/skills/impeccable/scripts/impeccable detect <changed files or directory>
papita agents verify      # pack files unchanged since install
```

Then walk the `ui-heuristics` checklist for the changed surface at the sizes it ships at
(narrow mobile, laptop, wide) in light and dark schemes, with keyboard only.

## Upgrading the pack

`papita agents install impeccable` re-installs the standard pin after a framework upgrade
(`papita agents list` shows installed and standard versions). A newer upstream version needs an
explicit pin: `papita agents install impeccable --version X.Y.Z --sha256 <archive sha256>`,
checked against upstream's `universal.zip.sig.json`. Never edit files inside the pack; local
edits show up as drift.

## Common mistakes

- Hard-coding colors, spacing or font sizes instead of `--papita-*` tokens.
- Adding a Google Fonts or CDN link (breaks CSP and leaks visitor data).
- Ignoring a detector rule project-wide to get a write through.
- Treating a redesign of an Operate screen as a Persuade page.
