import { act, cleanup, render, renderHook, screen, within } from "@testing-library/react";
import { userEvent } from "@testing-library/user-event";
import { useState } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  CalculatedCell,
  DataTable,
  NumberCellInput,
  paginateRows,
  TableColumnsMenu,
  TablePagination,
  useTablePreferences,
  type DataTableColumn,
  type TablePreferencesDefaults,
} from "../src/index.js";

interface Item {
  id: string;
  name: string;
  quantity: number;
}

const ITEMS: Item[] = [
  { id: "a", name: "Alpha", quantity: 2 },
  { id: "b", name: "Beta", quantity: 5 },
];

const COLUMNS: DataTableColumn<Item>[] = [
  { id: "name", header: "Name", cell: (row) => row.name, rowHeader: true },
  { id: "quantity", header: "Qty", cell: (row) => row.quantity, align: "end", footer: "7" },
  { id: "notes", header: "Notes", cell: () => "-" },
];

beforeEach(() => window.localStorage.clear());
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("DataTable", () => {
  it("renders headers, row headers, aligned cells and a footer", () => {
    render(<DataTable columns={COLUMNS} rows={ITEMS} rowKey={(row) => row.id} caption="Stock" />);
    const table = screen.getByRole("table", { name: "Stock" });
    expect(within(table).getAllByRole("columnheader").map((th) => th.textContent)).toEqual(["Name", "Qty", "Notes"]);
    expect(within(table).getByRole("rowheader", { name: "Alpha" })).toBeTruthy();
    const qty = within(table).getByText("5");
    expect(qty.className).toContain("papita-table__cell--end");
    expect(table.querySelector("tfoot")?.textContent).toBe("7");
    expect(screen.getByRole("region", { name: "Stock" }).tabIndex).toBe(0);
  });

  it("follows visibleColumns order and ignores unknown ids", () => {
    render(
      <DataTable
        columns={COLUMNS}
        rows={ITEMS}
        rowKey={(row) => row.id}
        aria-label="Items"
        visibleColumns={["quantity", "ghost", "name"]}
      />,
    );
    expect(screen.getAllByRole("columnheader").map((th) => th.textContent)).toEqual(["Qty", "Name"]);
  });

  it("falls back to all columns when none of the visible ids match", () => {
    render(<DataTable columns={COLUMNS} rows={ITEMS} rowKey={(row) => row.id} aria-label="Items" visibleColumns={["x"]} />);
    expect(screen.getAllByRole("columnheader")).toHaveLength(3);
  });

  it("omits the footer when no visible column has one", () => {
    const { container } = render(
      <DataTable columns={COLUMNS} rows={ITEMS} rowKey={(row) => row.id} aria-label="Items" visibleColumns={["name"]} />,
    );
    expect(container.querySelector("tfoot")).toBeNull();
  });

  it("shows the empty state across every column", () => {
    render(<DataTable columns={COLUMNS} rows={[]} rowKey={(row) => row.id} aria-label="Items" empty="Nothing yet" />);
    const cell = screen.getByText("Nothing yet");
    expect(cell.getAttribute("colspan")).toBe("3");
  });

  it("names the table from the title and renders toolbar actions", () => {
    render(
      <DataTable
        columns={COLUMNS}
        rows={ITEMS}
        rowKey={(row) => row.id}
        title="Receipt lines"
        toolbarEnd={<button type="button">Refresh</button>}
        density="compact"
        editable
        busy
      />,
    );
    const region = screen.getByRole("region", { name: "Receipt lines" });
    expect(screen.getByRole("button", { name: "Refresh" })).toBeTruthy();
    const root = region.parentElement as HTMLElement;
    expect(root.className).toContain("papita-table--compact");
    expect(root.className).toContain("papita-table--editable");
    expect(screen.getByRole("table").getAttribute("aria-busy")).toBe("true");
  });

  it("requires an accessible name", () => {
    vi.spyOn(console, "error").mockImplementation(() => undefined);
    expect(() => render(<DataTable columns={COLUMNS} rows={ITEMS} rowKey={(row) => row.id} />)).toThrow(TypeError);
  });
});

describe("NumberCellInput", () => {
  function Harness({ onCommit }: { onCommit?: () => void }) {
    const [value, setValue] = useState("1");
    return (
      <NumberCellInput
        value={value}
        onValueChange={setValue}
        onCommit={onCommit}
        aria-label="Discount percent, row 1"
        suffix="%"
        dirty
        invalid={value === "x"}
      />
    );
  }

  it("is a decimal text input that reports edits and commits on Enter", async () => {
    const onCommit = vi.fn();
    render(<Harness onCommit={onCommit} />);
    const input = screen.getByRole("textbox", { name: "Discount percent, row 1" }) as HTMLInputElement;
    expect(input.type).toBe("text");
    expect(input.inputMode).toBe("decimal");
    await userEvent.clear(input);
    await userEvent.type(input, "12,5{Enter}");
    expect(input.value).toBe("12,5");
    expect(onCommit).toHaveBeenCalledTimes(1);
    expect(input.closest(".papita-cell-input")?.hasAttribute("data-dirty")).toBe(true);
    expect(screen.getByText("%").getAttribute("aria-hidden")).toBe("true");
  });

  it("marks invalid input", async () => {
    render(<Harness />);
    const input = screen.getByRole("textbox");
    await userEvent.clear(input);
    await userEvent.type(input, "x{Enter}");
    expect(input.getAttribute("aria-invalid")).toBe("true");
  });

  it("requires an aria-label", () => {
    vi.spyOn(console, "error").mockImplementation(() => undefined);
    expect(() => render(<NumberCellInput value="" onValueChange={() => undefined} aria-label=" " />)).toThrow(
      TypeError,
    );
  });
});

describe("CalculatedCell", () => {
  it("renders the value, sublabel and muted state", () => {
    const { container } = render(<CalculatedCell value="3,213.00" sublabel="2,700.00 before tax" muted />);
    expect(container.textContent).toBe("3,213.002,700.00 before tax");
    expect(container.firstElementChild?.className).toContain("papita-calculated--muted");
  });
});

const PREFS: TablePreferencesDefaults = {
  columns: ["name", "quantity", "notes"],
  pageSize: 10,
  requiredColumns: ["name"],
};

describe("TableColumnsMenu", () => {
  function Harness() {
    const prefs = useTablePreferences("papita.table.menu", PREFS);
    return (
      <>
        <TableColumnsMenu preferences={prefs} columnLabels={{ name: "Name", quantity: "Qty", notes: "Notes" }} />
        <output data-testid="visible">{prefs.visibleColumns.join(",")}</output>
      </>
    );
  }

  it("toggles, reorders, locks required columns and resets", async () => {
    render(<Harness />);
    const trigger = screen.getByRole("button", { name: "Columns" });
    expect(trigger.getAttribute("aria-expanded")).toBe("false");
    await userEvent.click(trigger);
    expect(trigger.getAttribute("aria-expanded")).toBe("true");
    const panel = screen.getByRole("group", { name: "Show and order columns" });

    expect((within(panel).getByRole("checkbox", { name: "Name" }) as HTMLInputElement).disabled).toBe(true);
    await userEvent.click(within(panel).getByRole("checkbox", { name: "Notes" }));
    expect(screen.getByTestId("visible").textContent).toBe("name,quantity");

    await userEvent.click(within(panel).getByRole("button", { name: "Move Qty earlier" }));
    expect(screen.getByTestId("visible").textContent).toBe("quantity,name");
    expect((within(panel).getByRole("button", { name: "Move Qty earlier" }) as HTMLButtonElement).disabled).toBe(true);

    await userEvent.click(within(panel).getByRole("button", { name: "Reset columns" }));
    expect(screen.getByTestId("visible").textContent).toBe("name,quantity,notes");
  });

  it("locks the last visible column", async () => {
    render(<Harness />);
    await userEvent.click(screen.getByRole("button", { name: "Columns" }));
    await userEvent.click(screen.getByRole("checkbox", { name: "Qty" }));
    await userEvent.click(screen.getByRole("checkbox", { name: "Notes" }));
    expect(screen.getByTestId("visible").textContent).toBe("name");
    expect((screen.getByRole("checkbox", { name: "Name" }) as HTMLInputElement).disabled).toBe(true);
  });

  it("closes on Escape with focus back on the trigger, and on outside clicks", async () => {
    render(<Harness />);
    const trigger = screen.getByRole("button", { name: "Columns" });
    await userEvent.click(trigger);
    await userEvent.click(screen.getByRole("checkbox", { name: "Qty" }));
    await userEvent.keyboard("{Escape}");
    expect(trigger.getAttribute("aria-expanded")).toBe("false");
    expect(document.activeElement).toBe(trigger);

    await userEvent.click(trigger);
    await userEvent.click(document.body);
    expect(trigger.getAttribute("aria-expanded")).toBe("false");
  });

  it("exposes isColumnRequired on the preferences hook", () => {
    const { result } = renderHook(() => useTablePreferences("papita.table.req", PREFS));
    expect(result.current.isColumnRequired("name")).toBe(true);
    expect(result.current.isColumnRequired("notes")).toBe(false);
    act(() => result.current.setColumnVisible("name", false));
    expect(result.current.isColumnVisible("name")).toBe(true);
  });
});

describe("paginateRows", () => {
  const rows = Array.from({ length: 23 }, (_, i) => i);

  it("slices and clamps", () => {
    expect(paginateRows(rows, 1, 10)).toEqual({ rows: rows.slice(0, 10), page: 1, pageCount: 3, totalItems: 23 });
    expect(paginateRows(rows, 3, 10).rows).toEqual([20, 21, 22]);
    expect(paginateRows(rows, 99, 10).page).toBe(3);
    expect(paginateRows(rows, -4, 10).page).toBe(1);
    expect(paginateRows(rows, Number.NaN, 10).page).toBe(1);
    expect(paginateRows([], 1, 10)).toEqual({ rows: [], page: 1, pageCount: 1, totalItems: 0 });
    expect(paginateRows(rows, 1, 0).rows).toEqual([0]);
  });
});

describe("TablePagination", () => {
  it("moves between known pages and changes page size", async () => {
    const onPageChange = vi.fn();
    const onPageSizeChange = vi.fn();
    render(
      <TablePagination
        page={1}
        pageCount={3}
        onPageChange={onPageChange}
        pageSize={10}
        pageSizeOptions={[10, 25]}
        onPageSizeChange={onPageSizeChange}
      />,
    );
    const nav = screen.getByRole("navigation", { name: "Pagination" });
    expect(within(nav).getByText("Page 1 of 3")).toBeTruthy();
    expect((within(nav).getByRole("button", { name: "Previous page" }) as HTMLButtonElement).disabled).toBe(true);
    await userEvent.click(within(nav).getByRole("button", { name: "Next page" }));
    expect(onPageChange).toHaveBeenCalledWith(2);
    await userEvent.selectOptions(within(nav).getByRole("combobox", { name: "Rows per page" }), "25");
    expect(onPageSizeChange).toHaveBeenCalledWith(25);
  });

  it("uses hasNextPage for cursor paging and supports custom labels", () => {
    render(
      <TablePagination
        page={2}
        onPageChange={() => undefined}
        hasNextPage={false}
        labels={{ next: "Siguiente", status: (page) => `Página ${page}` }}
      />,
    );
    expect(screen.getByText("Página 2")).toBeTruthy();
    expect((screen.getByRole("button", { name: "Siguiente" }) as HTMLButtonElement).disabled).toBe(true);
    expect(screen.queryByRole("combobox")).toBeNull();
  });
});
