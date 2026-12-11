import { useId, useMemo, type ReactNode } from "react";

import { cx } from "./internal.js";

export type DataTableAlign = "start" | "center" | "end";
export type DataTableDensity = "comfortable" | "compact";

export interface DataTableColumn<Row> {
  /** Stable id; matches the ids given to `useTablePreferences`. */
  id: string;
  header: ReactNode;
  cell: (row: Row, index: number) => ReactNode;
  /** Footer content (totals); the footer row renders when any visible column has one. */
  footer?: ReactNode;
  /** Use `"end"` for numbers so digits line up. */
  align?: DataTableAlign | undefined;
  /** Render this column's cells as row headers (`<th scope="row">`), e.g. the item name. */
  rowHeader?: boolean | undefined;
  className?: string | undefined;
}

export interface DataTableProps<Row> {
  columns: readonly DataTableColumn<Row>[];
  rows: readonly Row[];
  rowKey: (row: Row, index: number) => string | number;
  /** Column ids to show, in order (`visibleColumns` from `useTablePreferences`). Defaults to all. */
  visibleColumns?: readonly string[] | undefined;
  /** Accessible name source; one of `caption`, `title` or `aria-label` is required. */
  caption?: ReactNode;
  /** Keep the caption for assistive technology but hide it visually. */
  captionHidden?: boolean | undefined;
  "aria-label"?: string | undefined;
  /** Toolbar heading; names the table when there is no caption or `aria-label`. */
  title?: ReactNode;
  /** Toolbar controls on the end side (columns menu, refresh, filters). */
  toolbarEnd?: ReactNode;
  /** Shown in a single full-width row when `rows` is empty. */
  empty?: ReactNode;
  density?: DataTableDensity | undefined;
  /** Tighter cell padding for tables whose cells hold inputs. */
  editable?: boolean | undefined;
  /** Marks the table busy while data is loading or saving. */
  busy?: boolean | undefined;
  rowClassName?: ((row: Row, index: number) => string | undefined) | undefined;
  className?: string | undefined;
}

function alignClass(align: DataTableAlign | undefined): string | undefined {
  return align === undefined || align === "start" ? undefined : `papita-table__cell--${align}`;
}

/**
 * Token-styled data table. Column order and visibility come from `visibleColumns`, so it pairs
 * with `useTablePreferences` and `TableColumnsMenu`; numbers align to the end, the footer carries
 * totals, and `editable` tightens cells for `NumberCellInput`. The scroll container is keyboard
 * focusable so wide tables can be scrolled without a pointer.
 */
export function DataTable<Row>({
  columns,
  rows,
  rowKey,
  visibleColumns,
  caption,
  captionHidden = false,
  "aria-label": ariaLabel,
  title,
  toolbarEnd,
  empty,
  density = "comfortable",
  editable = false,
  busy = false,
  rowClassName,
  className,
}: DataTableProps<Row>): ReactNode {
  const titleId = useId();
  const captionId = useId();
  const hasCaption = caption !== undefined && caption !== null;
  const hasTitle = title !== undefined && title !== null;
  if (!hasCaption && !hasTitle && (ariaLabel === undefined || ariaLabel.trim() === "")) {
    throw new TypeError("DataTable: provide `caption`, `title` or `aria-label` so the table has a name.");
  }

  const shown = useMemo(() => {
    if (visibleColumns === undefined) return columns;
    const byId = new Map(columns.map((column) => [column.id, column]));
    const picked = visibleColumns.flatMap((id) => byId.get(id) ?? []);
    return picked.length === 0 ? columns : picked;
  }, [columns, visibleColumns]);

  const hasFooter = shown.some((column) => column.footer !== undefined);
  const labelledBy = ariaLabel !== undefined ? undefined : hasCaption ? captionId : titleId;

  return (
    <div
      className={cx(
        "papita-table",
        `papita-table--${density}`,
        editable && "papita-table--editable",
        className,
      )}
    >
      {hasTitle || toolbarEnd !== undefined ? (
        <div className="papita-table__toolbar">
          {hasTitle ? (
            <div className="papita-table__title" id={titleId}>
              {title}
            </div>
          ) : (
            <span />
          )}
          {toolbarEnd !== undefined ? <div className="papita-table__actions">{toolbarEnd}</div> : null}
        </div>
      ) : null}
      <div
        className="papita-table__scroll"
        role="region"
        tabIndex={0}
        aria-label={ariaLabel}
        aria-labelledby={labelledBy}
      >
        <table className="papita-table__table" aria-busy={busy || undefined}>
          {hasCaption ? (
            <caption id={captionId} className={cx("papita-table__caption", captionHidden && "papita-visually-hidden")}>
              {caption}
            </caption>
          ) : null}
          <thead>
            <tr>
              {shown.map((column) => (
                <th
                  key={column.id}
                  scope="col"
                  className={cx("papita-table__head", alignClass(column.align), column.className)}
                >
                  {column.header}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.length === 0 ? (
              <tr>
                <td className="papita-table__empty" colSpan={shown.length}>
                  {empty}
                </td>
              </tr>
            ) : (
              rows.map((row, index) => (
                <tr key={rowKey(row, index)} className={rowClassName?.(row, index)}>
                  {shown.map((column) => {
                    const cellClass = cx("papita-table__cell", alignClass(column.align), column.className);
                    return column.rowHeader === true ? (
                      <th key={column.id} scope="row" className={cx(cellClass, "papita-table__row-head")}>
                        {column.cell(row, index)}
                      </th>
                    ) : (
                      <td key={column.id} className={cellClass}>
                        {column.cell(row, index)}
                      </td>
                    );
                  })}
                </tr>
              ))
            )}
          </tbody>
          {hasFooter ? (
            <tfoot>
              <tr>
                {shown.map((column) => (
                  <td
                    key={column.id}
                    className={cx("papita-table__foot", alignClass(column.align), column.className)}
                  >
                    {column.footer}
                  </td>
                ))}
              </tr>
            </tfoot>
          ) : null}
        </table>
      </div>
    </div>
  );
}
