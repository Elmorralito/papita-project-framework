import { useId, type ReactNode } from "react";

import { Button } from "./Button.js";
import { cx } from "./internal.js";

export interface PagedRows<Row> {
  rows: readonly Row[];
  /** 1-based page, clamped to `[1, pageCount]`. */
  page: number;
  pageCount: number;
  totalItems: number;
}

/** Slice `rows` for client-side paging; out-of-range or invalid pages are clamped. */
export function paginateRows<Row>(rows: readonly Row[], page: number, pageSize: number): PagedRows<Row> {
  const size = Number.isInteger(pageSize) && pageSize > 0 ? pageSize : 1;
  const pageCount = Math.max(1, Math.ceil(rows.length / size));
  const current = Number.isFinite(page) ? Math.min(pageCount, Math.max(1, Math.trunc(page))) : 1;
  const start = (current - 1) * size;
  return { rows: rows.slice(start, start + size), page: current, pageCount, totalItems: rows.length };
}

export interface TablePaginationLabels {
  navigation: string;
  previous: string;
  next: string;
  /** Status text; `pageCount` is `null` when the total is unknown (cursor paging). */
  status: (page: number, pageCount: number | null) => string;
  pageSize: string;
}

export const DEFAULT_TABLE_PAGINATION_LABELS: TablePaginationLabels = {
  navigation: "Pagination",
  previous: "Previous page",
  next: "Next page",
  status: (page, pageCount) => (pageCount === null ? `Page ${page}` : `Page ${page} of ${pageCount}`),
  pageSize: "Rows per page",
};

export interface TablePaginationProps {
  /** 1-based. */
  page: number;
  onPageChange: (page: number) => void;
  /** Known page count; omit for cursor paging and pass `hasNextPage` instead. */
  pageCount?: number | undefined;
  hasNextPage?: boolean | undefined;
  pageSize?: number | undefined;
  pageSizeOptions?: readonly number[] | undefined;
  /** Shows the page-size select when given with `pageSize` and `pageSizeOptions`. */
  onPageSizeChange?: ((pageSize: number) => void) | undefined;
  disabled?: boolean | undefined;
  labels?: Partial<TablePaginationLabels> | undefined;
  className?: string | undefined;
}

/** Previous / next controls with a page status and an optional page-size select. */
export function TablePagination({
  page,
  onPageChange,
  pageCount,
  hasNextPage,
  pageSize,
  pageSizeOptions,
  onPageSizeChange,
  disabled = false,
  labels,
  className,
}: TablePaginationProps): ReactNode {
  const text = { ...DEFAULT_TABLE_PAGINATION_LABELS, ...labels };
  const selectId = useId();
  const knownCount = pageCount !== undefined && Number.isInteger(pageCount) && pageCount > 0 ? pageCount : null;
  const canNext = knownCount !== null ? page < knownCount : hasNextPage === true;
  const showSize = onPageSizeChange !== undefined && pageSize !== undefined && (pageSizeOptions?.length ?? 0) > 0;

  return (
    <nav className={cx("papita-pagination", className)} aria-label={text.navigation}>
      {showSize ? (
        <span className="papita-pagination__size">
          <label htmlFor={selectId}>{text.pageSize}</label>
          <select
            id={selectId}
            className="papita-input papita-pagination__select"
            value={pageSize}
            disabled={disabled}
            onChange={(event) => onPageSizeChange(Number(event.target.value))}
          >
            {pageSizeOptions?.map((option) => (
              <option key={option} value={option}>
                {option}
              </option>
            ))}
          </select>
        </span>
      ) : null}
      <span className="papita-pagination__status" aria-live="polite">
        {text.status(page, knownCount)}
      </span>
      <Button variant="secondary" size="sm" disabled={disabled || page <= 1} onClick={() => onPageChange(page - 1)}>
        {text.previous}
      </Button>
      <Button variant="secondary" size="sm" disabled={disabled || !canNext} onClick={() => onPageChange(page + 1)}>
        {text.next}
      </Button>
    </nav>
  );
}
