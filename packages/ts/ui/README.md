# @papita/ui

Accessible, token-driven React 19 primitives shared by both frontend profiles (ADR-0008).
No Tailwind, no Radix, no CSS-in-JS: plain components plus one stylesheet whose classes are
prefixed `papita-` and whose values all come from `@papita/web-core` token roles.

```tsx
import "@papita/web-core/tokens.css"; // token roles (load first)
import "@papita/ui/ui.css";           // component styles
import { Button, Dialog, FormField, Input } from "@papita/ui";
```

Peer dependencies: `react` and `react-dom` 19+, and `@papita/web-core` (same framework
version). Brand styling belongs in your app: override the `--papita-*` roles, not these classes.

## Install

Install `@papita/web-core` alongside `@papita/ui`, both from the same framework tag:

```sh
pnpm add \
  "@papita/web-core@github:Elmorralito/papita-project-framework#vX.Y.Z&path:/packages/ts/web-core" \
  "@papita/ui@github:Elmorralito/papita-project-framework#vX.Y.Z&path:/packages/ts/ui"
```

`dist` is not committed: a git install builds it with each package's `prepare` script
(`tsc`), and the tarball ships `src` so source and declaration maps resolve. pnpm may skip
dependency build scripts unless the packages are allowed, e.g.
`onlyBuiltDependencies: ["@papita/web-core", "@papita/ui"]` in `pnpm-workspace.yaml` (or
`"pnpm": { "onlyBuiltDependencies": [...] }` in `package.json`). Requires Node.js 22+.

## Components

| Export | Purpose and accessibility contract |
| --- | --- |
| `Button` | `variant`: `primary` \| `secondary` \| `ghost` \| `danger`; `size`: `sm` \| `md` \| `lg`. Defaults to `type="button"`. `loading` shows a spinner, sets `aria-busy` and disables the button so a submit cannot fire twice. |
| `IconButton` | Icon-only button; the required `label` becomes `aria-label` and the icon is `aria-hidden`. |
| `Input` | Styled `<input>`; inside a `FormField` it receives id and ARIA wiring automatically. `invalid` sets `aria-invalid` when used standalone. |
| `FormField` | Label + control + description + error, linked with `useId`: `<label for>`, `aria-describedby` (description, then error, then the control's own ids), `aria-invalid` when `error` is set, `aria-required` when `required`. Wires `Input` and native `input`/`select`/`textarea`; use the render prop or `useFormFieldControl()` for custom controls. |
| `Dialog` | Portal to `document.body` (or `container`); `role="dialog"` (`alertdialog` with `alert`), `aria-modal`, labelled by `title`, described by `description`. Focus moves inside on open (`initialFocusRef`, else first focusable, else the dialog), Tab/Shift+Tab are trapped, focus that escapes is pulled back, Escape closes (also when focus has left the panel, but not from inside another `aria-modal` element; only the topmost dialog closes, where a nested dialog always sits above the one it is rendered in), focus returns to the trigger (or `finalFocusRef`), and body scroll is locked (reference-counted for nested dialogs). Backdrop clicks close unless `alert` or `closeOnBackdropClick={false}`, and never move focus out of the dialog. |
| `StatusNotice` | Polite live region (`role="status"`, `aria-atomic`) with tones `ok` \| `warn` \| `block` \| `info`. Tone is shown with an icon and text, never color alone. Keep it mounted and change its content so updates are announced. |
| `FocusAlert` | `role="alert"` that takes focus on mount and whenever `focusKey` changes, e.g. after a failed submit. |
| `ErrorPanel` | Turns any caught value into a safe summary: the `ApiError` envelope message (user-safe by contract) or a generic message for everything else, plus the correlation id with a copy button and a polite "Copied" announcement. Never renders stack traces, `cause`, `details` or plain `Error.message`. `describe(error)` maps errors (e.g. by `errorCode`) to localized text; `labels` localizes the chrome. |
| `ErrorBoundary` | Class boundary with `fallback={({ error, reset }) => …}`, `onError`, `onReset` and `resetKeys`. A `resetKeys` change resets an error that was already showing; an error thrown by the render that changed the keys stays caught (no `onReset`, reported once). |
| `useTablePreferences` | Column visibility, column order and page size persisted in `localStorage`. |
| `DataTable` | Table with typed column definitions; order and visibility from `visibleColumns`. Requires a name (`caption`, `title` or `aria-label`); `rowHeader` columns render `<th scope="row">`; the scroll region is keyboard focusable; `busy` sets `aria-busy`. |
| `NumberCellInput` | Table-cell number input: `type="text"` with `inputMode="decimal"` (separators are parsed explicitly, not coerced), required `aria-label`, `onCommit` on Enter, `suffix`, `dirty`, `invalid`. |
| `CalculatedCell` | Read-only derived value with an optional sublabel and muted state. |
| `TableColumnsMenu` | Disclosure menu to show, hide and reorder columns; required and last visible columns are locked; Escape returns focus to the trigger. |
| `TablePagination` | Previous/next, page status (polite live region) and an optional page-size select; works with a known `pageCount` or cursor paging (`hasNextPage`). `paginateRows` slices client-side data. |

```tsx
<FormField label="Email" description="Used for sign-in." error={errors.email} required>
  <Input type="email" name="email" autoComplete="email" />
</FormField>

<FormField label="Due date" error={errors.due}>
  {(control) => <DatePicker {...control} />}
</FormField>

<Dialog open={open} onClose={() => setOpen(false)} title="Delete item?" alert
  footer={<><Button variant="secondary" onClick={() => setOpen(false)}>Cancel</Button>
           <Button variant="danger" loading={pending} onClick={confirm}>Delete</Button></>}>
  This cannot be undone.
</Dialog>

<ErrorBoundary resetKeys={[pathname]} fallback={({ error, reset }) => <ErrorPanel error={error} onRetry={reset} />}>
  <Page />
</ErrorBoundary>
```

## Table preferences

```ts
const prefs = useTablePreferences(`acme.items.${userId}`, {
  columns: ["name", "status", "owner", "updated"], // known ids, default order
  hiddenColumns: ["owner"],
  pageSize: 25,
  pageSizeOptions: [10, 25, 50],
  requiredColumns: ["name"],                        // can never be hidden
});

prefs.visibleColumns;            // ordered, without hidden columns
prefs.toggleColumn("owner");
prefs.moveColumn("updated", -1);
prefs.setPageSize(50);
prefs.reset();                   // defaults + removes the stored entry
```

- Stored data is versioned and validated field by field: corrupt JSON, wrong types, oversized
  values, unknown or duplicate columns and disallowed page sizes fall back to defaults; new
  columns are appended. The last visible column cannot be hidden.
- Storage that throws (private mode, quota, disabled) degrades to in-memory state.
- Reads happen in a layout effect, so server rendering always uses defaults (`hydrated: false`)
  and there is no hydration mismatch. Changes sync across tabs through the `storage` event.
- Scope the key per user when people share a browser profile. Preferences are not secrets, but
  never put sensitive data in the key or values.
- `parseTablePreferences(raw, defaults)` exposes the same validation without React.

## Data tables

```tsx
const prefs = useTablePreferences(`acme.lines.${userId}`, { columns: ["item", "qty", "total"], pageSize: 25 });
const format = numberFormatForLocale(locale);
const page = paginateRows(lines, pageNumber, prefs.preferences.pageSize);

const columns: DataTableColumn<Line>[] = [
  { id: "item", header: "Item", cell: (line) => line.name, rowHeader: true },
  {
    id: "qty",
    header: "Qty",
    align: "end",
    cell: (line) => (
      <NumberCellInput
        aria-label={`Quantity, ${line.name}`}
        value={drafts[line.id] ?? line.quantity}
        onValueChange={(value) => setDraft(line.id, value)}
        invalid={parseDecimal(drafts[line.id] ?? line.quantity, format) === null}
        onCommit={() => save(line.id)}
      />
    ),
  },
  { id: "total", header: "Total", align: "end", cell: (line) => <CalculatedCell value={money(line.total)} />, footer: money(sum) },
];

<DataTable
  title="Lines"
  toolbarEnd={<TableColumnsMenu preferences={prefs} columnLabels={{ item: "Item", qty: "Qty", total: "Total" }} />}
  columns={columns}
  rows={page.rows}
  rowKey={(line) => line.id}
  visibleColumns={prefs.visibleColumns}
  editable
  empty="No lines yet."
/>
<TablePagination page={page.page} pageCount={page.pageCount} onPageChange={setPageNumber}
  pageSize={prefs.preferences.pageSize} pageSizeOptions={[10, 25, 50]} onPageSizeChange={prefs.setPageSize} />
```

- Compute totals with `computeLineAmounts` / `sumDecimals` from `@papita/web-core`, never with
  float arithmetic; the server recomputes them on save.
- Every visible string has a `labels` prop (`DEFAULT_TABLE_COLUMNS_MENU_LABELS`,
  `DEFAULT_TABLE_PAGINATION_LABELS`) for localization.
- The dirty cue on `NumberCellInput` is visual; also report unsaved changes in text (for
  example a `StatusNotice`).

## Styling and accessibility

- Visible focus ring on every interactive primitive via `--papita-focus` (`:focus-visible`),
  with a `Highlight` fallback and forced-colors support.
- Minimum target size from `--papita-target` / `--papita-target-min` (44px / 24px defaults).
- Motion uses token durations, which drop to `0ms` under `prefers-reduced-motion`; spinner and
  dialog animations are disabled there too.

## Development

`@papita/web-core` (a `workspace:*` dev dependency here) resolves to its `dist`. `pnpm install`
builds it through `prepare`; after changing web-core, rebuild it first:

```sh
pnpm --filter @papita/web-core build
pnpm --filter @papita/ui build
pnpm --filter @papita/ui typecheck
pnpm --filter @papita/ui test        # Vitest + jsdom + Testing Library
```
