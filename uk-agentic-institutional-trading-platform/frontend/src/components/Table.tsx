import type { ReactNode } from 'react';

export interface Column<T> {
  key: string;
  header: ReactNode;
  /** right-aligned tabular numerals */
  numeric?: boolean;
  cell: (row: T, index: number) => ReactNode;
  /** marks the row header cell (<th scope="row">) */
  rowHeader?: boolean;
  width?: string;
  /** long free text: allowed to wrap (every other cell stays on one line) */
  wrap?: boolean;
}

export interface TableProps<T> {
  caption: string;
  /** visually hide the caption (it still names the table for assistive tech) */
  hideCaption?: boolean;
  columns: Array<Column<T>>;
  rows: ReadonlyArray<T>;
  rowKey: (row: T, index: number) => string;
  rowClassName?: (row: T) => string | undefined;
  footer?: ReactNode;
  dense?: boolean;
}

/**
 * Data table in a keyboard-scrollable region. Rows are not click targets: any row action is a
 * real <button> or <a> inside a cell, so the table is fully operable from the keyboard.
 */
export function Table<T>({ caption, hideCaption, columns, rows, rowKey, rowClassName, footer, dense }: TableProps<T>) {
  return (
    // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex -- scrollable regions must be focusable to scroll by keyboard
    <div className="table-scroll" role="region" aria-label={caption} tabIndex={0}>
      <table className={`table${dense ? ' table-dense' : ''}`}>
        <caption className={hideCaption ? 'sr-only' : undefined}>{caption}</caption>
        <thead>
          <tr>
            {columns.map((column) => (
              <th key={column.key} scope="col" className={column.numeric ? 'num' : undefined} style={column.width ? { width: column.width } : undefined}>
                {column.header}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row, index) => (
            <tr key={rowKey(row, index)} className={rowClassName?.(row)}>
              {columns.map((column) => column.rowHeader ? (
                <th key={column.key} scope="row" className={column.numeric ? 'num' : column.wrap ? 'wrap' : undefined}>{column.cell(row, index)}</th>
              ) : (
                <td key={column.key} className={column.numeric ? 'num' : column.wrap ? 'wrap' : undefined}>{column.cell(row, index)}</td>
              ))}
            </tr>
          ))}
        </tbody>
        {footer ? <tfoot>{footer}</tfoot> : null}
      </table>
    </div>
  );
}
