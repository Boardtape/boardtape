// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// A table that becomes stacked cards where it does not fit (UI-2: nothing
// scrolls sideways). It is a real <table> at every width. Below 40rem of its
// container, or 64rem for a `wide` one, styles.css lays each row out as a card,
// with each cell's column name beside its value; the explicit roles keep it a
// table for screen readers once its display has changed, which some browsers
// otherwise drop.

import type { Key, ReactNode } from "react";

export interface Column<T> {
  key: string;
  header: string;
  cell(row: T): ReactNode;
  // Timecodes, sizes, counts: the mono face with tabular numerals (UI-1).
  numeric?: boolean;
}

export interface DataTableProps<T> {
  caption: ReactNode;
  columns: readonly Column<T>[];
  rows: readonly T[];
  rowKey(row: T): Key;
  // Shown in place of the rows when there are none.
  empty: ReactNode;
  // For a table whose columns need more than 40rem: it becomes cards below 64rem.
  wide?: boolean;
}

export function DataTable<T>({ caption, columns, rows, rowKey, empty, wide = false }: DataTableProps<T>) {
  return (
    <div className={wide ? "data-table data-table-wide" : "data-table"}>
      <table role="table">
        <caption>{caption}</caption>
        <thead role="rowgroup">
          <tr role="row">
            {columns.map((c) => (
              <th key={c.key} role="columnheader" scope="col" className={c.numeric ? "numeric" : undefined}>
                {c.header}
              </th>
            ))}
          </tr>
        </thead>
        <tbody role="rowgroup">
          {rows.length === 0 ? (
            <tr role="row">
              <td role="cell" colSpan={columns.length} className="data-table-empty">
                {empty}
              </td>
            </tr>
          ) : (
            rows.map((row) => (
              <tr key={rowKey(row)} role="row">
                {columns.map((c) => (
                  <td key={c.key} role="cell" className={c.numeric ? "numeric tc" : undefined}>
                    <span className="data-table-label" aria-hidden="true">
                      {c.header}
                    </span>
                    <span className="data-table-value">{c.cell(row)}</span>
                  </td>
                ))}
              </tr>
            ))
          )}
        </tbody>
      </table>
    </div>
  );
}
