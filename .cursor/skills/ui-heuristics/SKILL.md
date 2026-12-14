---
name: ui-heuristics
description: >-
  Heuristic UX, accessibility, security and AI-interaction review for UI changes in a Papita
  app, aligned with the Impeccable pack and the framework's tokens and primitives. Use when
  reviewing, auditing, critiquing or finishing a screen, component, form, flow or PR that
  changes UI, or when asked for a usability or accessibility check.
---

# UI heuristics

A review checklist, not a style guide: `DESIGN.md` and the Impeccable pack decide the look; these
heuristics decide whether the result is usable, accessible, safe and honest. If Impeccable is
installed, run its `audit` or `critique` flow first and use this list for the framework-specific
checks it does not know about.

## How to run a review

1. Name the surface, its mode (Operate, Read, Persuade, Experience) and its primary task.
2. Exercise it for real: narrow mobile (360 px), laptop (1280 px) and wide (1920 px); light and
   dark; keyboard only; 200% zoom; `prefers-reduced-motion`. Use seed data, never production data.
3. Walk the sections below. Record each finding as
   `H-ID · severity · where · what happens · fix`.
4. Severity: **blocker** (fails WCAG AA, loses data, leaks data, unsafe action) · **major** (task
   failure or serious confusion likely) · **minor** (friction) · **polish**.
5. Fix blockers and majors before merge; list minors and polish in the PR.

## H1. Usability (Nielsen, adapted)

| ID | Check |
|---|---|
| H1.1 Visibility of status | Every async action shows progress within 100 ms and an outcome (`StatusNotice`); long work shows determinate progress or a background-job state |
| H1.2 Match the real world | Labels use the user's words; dates, numbers and currency are locale-formatted; time zones are explicit where they matter |
| H1.3 Control and freedom | Cancel, back and undo exist; destructive actions confirm with the object's name or offer undo; dialogs close with Escape |
| H1.4 Consistency | Same action, same word, same place; `@papita/ui` primitives and tokens over one-off styles |
| H1.5 Error prevention | Inline validation on blur, constraints shown before submit, double submit blocked, idempotency key sent on unsafe requests |
| H1.6 Recognition over recall | Visible labels (no placeholder-only fields), remembered table preferences (`useTablePreferences`), recent values offered |
| H1.7 Efficiency | Keyboard paths for frequent tasks, bulk actions where lists are long, sensible defaults |
| H1.8 Minimalist design | Each screen has one primary action; secondary data is progressive, not removed |
| H1.9 Recover from errors | Errors say what happened and what to do, map from `ApiError` codes, keep user input, and offer retry (respecting `Retry-After`) |
| H1.10 Help | Contextual hints near the hard parts; links to docs for complex flows |

## H2. Accessibility floor (WCAG 2.2 AA)

| ID | Check |
|---|---|
| H2.1 Contrast | Text 4.5:1 (large 3:1), UI components and focus indicators 3:1, in light and dark schemes |
| H2.2 Keyboard | Everything operable by keyboard in a logical order; no traps; visible focus (`--papita-focus*`) never removed |
| H2.3 Names and roles | Native elements first; every control has an accessible name; icon-only buttons use `IconButton` with a label |
| H2.4 Forms | `FormField` ties label, hint and error to the control; errors are announced and focusable (`FocusAlert`) |
| H2.5 Targets | Pointer targets at least 24×24 px (`--papita-target-min`), 44 px (`--papita-target`) on touch-first screens |
| H2.6 Motion | Nothing flashes more than 3 times per second; motion respects `prefers-reduced-motion` |
| H2.7 Reflow and zoom | Usable at 320 px width and 200% zoom without horizontal scrolling (except data tables) |
| H2.8 Structure | One `h1`, ordered headings, landmarks, `lang` set, page titles unique per route |
| H2.9 Dialogs | `Dialog` traps focus, restores it on close, and has a title |
| H2.10 Status messages | Live updates use polite live regions; nothing relies on color alone |

## H3. Data-heavy (Operate) screens

| ID | Check |
|---|---|
| H3.1 States | Loading (skeleton, not spinner-only), empty (explains and offers the first action), error (`ErrorPanel`), partial and permission-denied states all designed |
| H3.2 Tables | Sticky header, sortable columns announce sort state, numeric columns right-aligned with tabular figures, pagination or cursor state preserved in the URL |
| H3.3 Long content | Long names, large numbers and translations do not break layout; truncation has a full-value tooltip or detail view |
| H3.4 Filters and search | Current filters visible and removable; search syntax (if any) documented inline |
| H3.5 Exports | CSV exports use `toCsv` / `safeCsvCell` from `@papita/web-core` (formula-injection safe); large exports run as jobs with status |

## H4. Security-sensitive UX

| ID | Check |
|---|---|
| H4.1 No secrets in the UI layer | No tokens or keys in URLs, local storage, logs, analytics events or error toasts |
| H4.2 Session | Expiry and re-authentication are graceful: work in progress is not lost; CSRF or origin errors show a "refresh and retry" message, not a raw 403 |
| H4.3 Redirects | Return-to links go through `safeRedirectPath` (`@papita/next-bff`); no user-controlled absolute URLs |
| H4.4 Destructive and privileged actions | Confirmation names the object and consequence; irreversible actions say so; privileged actions show who will be affected |
| H4.5 Untrusted content | User-generated text is rendered as text, never as HTML; uploaded file names are sanitized for display and download |
| H4.6 Third parties | No new external scripts, fonts, pixels or embeds without a CSP change and review |

## H5. AI-assisted features

| ID | Check |
|---|---|
| H5.1 Labelled | AI-produced content is visibly marked as a suggestion |
| H5.2 Human decides | An explicit accept, edit or reject step precedes any business effect; nothing auto-applies |
| H5.3 Provenance | The user can see what input the suggestion was based on and when it was generated |
| H5.4 Uncertainty | Low-confidence or failed suggestions degrade to the manual flow without blocking the task |
| H5.5 Privacy | The UI says when data is sent to a model; personal data is not sent unless the product requires and discloses it |

## H6. Craft (with Impeccable)

| ID | Check |
|---|---|
| H6.1 Tokens | Colors, spacing, type, radius, shadow and motion come from `--papita-*` tokens or DESIGN.md overrides |
| H6.2 Hierarchy | The primary action and the most important number or status are obvious within 5 seconds |
| H6.3 Rhythm | Spacing follows the token scale; alignment is consistent across breakpoints |
| H6.4 Detector clean | Impeccable detector findings are fixed or carry a narrow, reasoned ignore |
| H6.5 Mode fit | Operate screens stay restrained; expressive treatments are reserved for Persuade and Experience surfaces |

## Output

A Markdown review: surface and mode, environments tested, findings table sorted by severity,
fixes applied (with files), and open items for the human. Report only checks you performed.
