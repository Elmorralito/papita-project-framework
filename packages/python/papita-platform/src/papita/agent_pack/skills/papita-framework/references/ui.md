# `@papita/ui`

`pnpm add "@papita/ui@github:Elmorralito/papita-project-framework#vX.Y.Z&path:/packages/ts/ui"`
(pin the framework tag). Peer dependencies: `react` and `react-dom` 19+ and `@papita/web-core`:
install `"@papita/web-core@github:Elmorralito/papita-project-framework#vX.Y.Z&path:/packages/ts/web-core"`
alongside it from the same tag. Node.js 22+. `dist` is not committed: git installs build it with
each package's `prepare` script (`tsc`), so pnpm may need both allowed to run build scripts
(`onlyBuiltDependencies: ["@papita/web-core", "@papita/ui"]` in `pnpm-workspace.yaml`, or
`pnpm.onlyBuiltDependencies` in `package.json`).

Accessible, token-driven React 19 primitives shared by both frontend profiles. No Tailwind,
Radix or CSS-in-JS: plain components plus one stylesheet (`@papita/ui/ui.css`) whose classes
are prefixed `papita-` and whose values all come from the `@papita/web-core` token roles.
Accessibility wiring (labels, `aria-describedby`, focus management, live regions) is built in,
so app code composes primitives instead of re-implementing it.

## Use it for

- Buttons, icon buttons, inputs and labelled form fields with error and help text.
- Modal and alert dialogs with focus trap, Escape, focus restore and scroll lock.
- Status messages, focus-taking alerts and safe error summaries with a correlation id.
- Render-error boundaries and persisted table column/page-size preferences.

## Quick start

```tsx
import "@papita/web-core/tokens.css"; // token roles first
import "@papita/ui/ui.css";
import { useState } from "react";
import { Button, Dialog, ErrorPanel, FormField, Input } from "@papita/ui";

export function RenameItem({ onSave }: { onSave: (name: string) => Promise<void> }) {
  const [open, setOpen] = useState(false);
  const [name, setName] = useState("");
  const [error, setError] = useState<unknown>(null);
  const [pending, setPending] = useState(false);

  async function save() {
    setPending(true);
    setError(null);
    try {
      await onSave(name); // a use case from the app's data layer, not logic in the component
      setOpen(false);
    } catch (caught) {
      setError(caught);
    } finally {
      setPending(false);
    }
  }

  return (
    <>
      <Button onClick={() => setOpen(true)}>Rename</Button>
      <Dialog open={open} onClose={() => setOpen(false)} title="Rename item"
        footer={<>
          <Button variant="secondary" onClick={() => setOpen(false)}>Cancel</Button>
          <Button loading={pending} onClick={save}>Save</Button>
        </>}>
        <ErrorPanel error={error} />
        <FormField label="Name" description="Shown in lists." required>
          <Input value={name} onChange={(e) => setName(e.target.value)} autoComplete="off" />
        </FormField>
      </Dialog>
    </>
  );
}
```

App shell: `<ErrorBoundary resetKeys={[pathname]} fallback={({ error, reset }) => <ErrorPanel error={error} onRetry={reset} />}>`.

## Key APIs

| Name | Purpose |
|---|---|
| `Button` | `variant`: `primary` \| `secondary` \| `ghost` \| `danger`; `size`: `sm` \| `md` \| `lg`; `loading` sets `aria-busy` and disables it. Defaults to `type="button"` |
| `IconButton` | Icon-only button; required `label` becomes `aria-label`, the icon is `aria-hidden` |
| `Input` | Styled `<input>`; wired automatically inside `FormField`; `invalid` when standalone |
| `FormField` | `label`, `description?`, `error?`, `required?`, `id?`; links label, description and error with `useId`. Wires `Input` and native `input`/`select`/`textarea`; custom controls use the render prop `(control) => …` or `useFormFieldControl()` |
| `Dialog` | `open`, `onClose`, `title`, `description?`, `footer?`, `size?`, `alert?` (`role="alertdialog"`), `initialFocusRef?`, `finalFocusRef?`, `closeLabel?`, `hideCloseButton?`, `closeOnBackdropClick?`, `container?`. Escape closes only the topmost dialog (a nested dialog sits above the one it is rendered in), also when focus has left the panel but not from inside another `aria-modal` element; backdrop clicks never move focus out |
| `StatusNotice` | Polite live region; `tone`: `ok` \| `warn` \| `block` \| `info` (icon and text, never colour alone); `title?`, `actions?` |
| `FocusAlert` | `role="alert"` that takes focus on mount and when `focusKey` changes |
| `ErrorPanel` | `error`, `title?`, `describe?`, `labels?`, `onRetry?`, `autoFocus=true`; shows the `ApiError` message or a generic one plus a copyable correlation id. `DEFAULT_ERROR_PANEL_LABELS` |
| `ErrorBoundary` | `fallback={({ error, reset }) => …}`, `onError?`, `onReset?`, `resetKeys?` (a key change resets an error already shown; an error thrown by the render that changed the keys stays caught) |
| `useTablePreferences(storageKey, { columns, pageSize, hiddenColumns?, pageSizeOptions?, requiredColumns? })` | `visibleColumns`, `hydrated`, `toggleColumn`, `setColumnVisible`, `moveColumn`, `setColumnOrder`, `setPageSize`, `reset`; `parseTablePreferences` without React; `isColumnRequired` |
| `DataTable<Row>` | `columns` (`id`, `header`, `cell`, `footer?`, `align?`, `rowHeader?`), `rows`, `rowKey`, `visibleColumns?`, a name (`caption` / `title` / `aria-label`), `toolbarEnd?`, `empty?`, `density?`, `editable?`, `busy?` |
| `NumberCellInput` | `value`, `onValueChange`, required `aria-label`, `onCommit?` (Enter), `suffix?`, `dirty?`, `invalid?`; text input with `inputMode="decimal"` |
| `CalculatedCell` | `value`, `sublabel?`, `muted?` |
| `TableColumnsMenu` | `preferences` (hook result), `columnLabels`, `labels?` |
| `TablePagination` / `paginateRows` | `page`, `onPageChange`, `pageCount?` or `hasNextPage?`, `pageSize?`, `pageSizeOptions?`, `onPageSizeChange?`, `labels?` |

## Invariants

- No domain logic in UI: components render state and call use cases or hooks from the app's
  data layer (`@papita/web-core` client); primitives never fetch and never encode business rules.
- Use the primitives instead of raw `<button>` or `<div role="dialog">`. Every control has an
  accessible name: wrap it in `FormField` (or spread `useFormFieldControl()`), give
  `IconButton` a `label`, give every `Dialog` a `title`.
- Errors render through `ErrorPanel` (or `describe` for localized text); never render stack
  traces, `cause`, `details`, `componentStack` or a plain `Error.message`.
- Status is never colour-only; keep `StatusNotice` mounted and change its content so updates
  are announced. Move focus to blocking errors with `FocusAlert` or `ErrorPanel`.
- Style by overriding `--papita-*` roles in an app stylesheet loaded after both stylesheets;
  never remove focus rings, minimum target sizes or reduced-motion handling.
- Submit buttons use `loading` so a submit cannot fire twice; the request still carries one
  idempotency key per logical submit.
- `useTablePreferences` keys are scoped per user and never contain sensitive data.
- Amounts shown in tables are computed with the `@papita/web-core` decimal helpers, never
  float arithmetic, and typed numbers are parsed with an explicit `NumberFormat`.

## Extension points

- `className` on every primitive; native props pass through `Button` and `Input`.
- `FormField` render prop and `useFormFieldControl()` for date pickers, comboboxes and other
  custom controls.
- `ErrorPanel` `describe` (map `errorCode` to i18n text) and `labels`; `ErrorBoundary`
  `onError` for telemetry and `onReset` to refetch.
- `Dialog` `initialFocusRef`, `finalFocusRef`, `container`, `size`.

## Verify

```bash
pnpm --filter @papita/web-core build   # @papita/ui resolves web-core (workspace dev dependency) from dist
pnpm --filter @papita/ui build
pnpm --filter @papita/ui typecheck
pnpm --filter @papita/ui test          # Vitest + jsdom + Testing Library
# in the app: query by role and label (getByRole("dialog", { name }), getByLabelText) in tests
```

## Common mistakes

- Installing `@papita/ui` without `@papita/web-core` (a peer dependency), or from a different tag.
- Forgetting `@papita/ui/ui.css`, or loading brand overrides before `tokens.css`.
- Expecting `<Button>` to submit a form without `type="submit"`.
- Putting a custom control directly inside `FormField` without the render prop, so the label
  and error are not linked.
- Mounting `StatusNotice` only when there is a message, so screen readers miss it.
- Fetching data or computing domain values inside presentational components.
