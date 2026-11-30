import { useState } from 'react';
import type { ReactNode } from 'react';
import type { Json } from '../api/types';
import { DASH, formatAuto, formatLondon, humanizeKey, isDecimalString, parseDecimal } from '../lib/format';

/**
 * Generic, faithful renderer for API objects whose shape differs per engine.
 * Nothing is computed: scalars are printed as sent (decimal strings keep their digits and gain
 * thousands separators; ISO instants are shown in London time).
 */

function isScalar(value: Json | undefined): value is string | number | boolean | null {
  return value === null || typeof value !== 'object';
}

function isPlainObject(value: Json | undefined): value is { [key: string]: Json } {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

const ISO_INSTANT = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}/;
const HEXISH = /^[0-9a-f]{32,}$/i;

function groupExact(text: string): string {
  const d = parseDecimal(text);
  if (!d) return text;
  const intDigits = text.replace(/^[+-]/, '').split('.')[0] ?? '';
  if (intDigits.length < 5) return text;
  return formatAuto(text, d.scale, Math.max(d.scale, 0));
}

export function Scalar({ value }: { value: string | number | boolean | null }): ReactNode {
  if (value === null) return <span className="muted">{DASH}</span>;
  if (typeof value === 'boolean') {
    return <span className={value ? 'bool-yes' : 'bool-no'}><span aria-hidden="true">{value ? '✓ ' : '✕ '}</span>{value ? 'Yes' : 'No'}</span>;
  }
  if (typeof value === 'number') {
    if (Number.isInteger(value)) return <span className="num">{Math.abs(value) >= 10000 ? formatAuto(value, 0, 0) : String(value)}</span>;
    if (value !== 0 && Math.abs(value) < 1e-6) return <span className="num">{value.toExponential(3)}</span>;
    return <span className="num">{formatAuto(value, 0, 6)}</span>;
  }
  if (value === '') return <span className="muted">(empty)</span>;
  if (isDecimalString(value)) return <span className="num">{groupExact(value)}</span>;
  if (ISO_INSTANT.test(value)) return <time dateTime={value}>{formatLondon(value)}</time>;
  if (HEXISH.test(value)) return <code className="mono mono-wrap">{value}</code>;
  return <>{value}</>;
}

function ObjectTable({ rows, depth }: { rows: Array<{ [key: string]: Json }>; depth: number }) {
  const [showAll, setShowAll] = useState(false);
  const columns: string[] = [];
  for (const row of rows) for (const key of Object.keys(row)) if (!columns.includes(key)) columns.push(key);
  const limit = 25;
  const shown = showAll ? rows : rows.slice(0, limit);
  return (
    <div className="tree-table">
      {/* eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex -- scrollable region */}
      <div className="table-scroll" tabIndex={0} role="region" aria-label="Nested table">
        <table className="table table-dense">
          <thead>
            <tr>{columns.map((column) => <th key={column} scope="col">{humanizeKey(column)}</th>)}</tr>
          </thead>
          <tbody>
            {shown.map((row, index) => (
              <tr key={index}>
                {columns.map((column) => {
                  const cell = row[column];
                  return (
                    <td key={column} className={typeof cell === 'number' || isDecimalString(cell) ? 'num' : undefined}>
                      {cell === undefined ? <span className="muted">{DASH}</span> : <DataTree value={cell} depth={depth + 2} inline />}
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {rows.length > limit ? (
        <button type="button" className="btn btn-quiet" onClick={() => setShowAll((v) => !v)}>
          {showAll ? `Show first ${limit} rows` : `Show all ${rows.length} rows (${rows.length - limit} hidden)`}
        </button>
      ) : null}
    </div>
  );
}

export interface DataTreeProps {
  value: Json | undefined;
  depth?: number;
  /** render compactly inside a table cell */
  inline?: boolean;
  /** keys to leave out at the top level (already shown elsewhere on the page) */
  omit?: ReadonlyArray<string>;
  /** nesting level from which sub-objects start collapsed */
  collapseFrom?: number;
}

export function DataTree({ value, depth = 0, inline, omit, collapseFrom = 1 }: DataTreeProps): ReactNode {
  if (value === undefined) return <span className="muted">{DASH}</span>;
  if (isScalar(value)) return <Scalar value={value} />;

  if (Array.isArray(value)) {
    if (value.length === 0) return <span className="muted">none</span>;
    if (value.every(isScalar)) {
      const scalars = value as Array<string | number | boolean | null>;
      const short = scalars.every((item) => String(item).length <= 28);
      if (short) {
        return <span className="inline-list">{scalars.map((item, index) => <span key={index}><Scalar value={item} />{index < scalars.length - 1 ? ', ' : ''}</span>)}</span>;
      }
      return <ul className="tight">{scalars.map((item, index) => <li key={index}><Scalar value={item} /></li>)}</ul>;
    }
    if (value.every(isPlainObject)) {
      if (inline) {
        return (
          <details className="tree-details">
            <summary>{value.length} item{value.length === 1 ? '' : 's'}</summary>
            <ObjectTable rows={value as Array<{ [key: string]: Json }>} depth={depth} />
          </details>
        );
      }
      return <ObjectTable rows={value as Array<{ [key: string]: Json }>} depth={depth} />;
    }
    return <ul className="tight">{value.map((item, index) => <li key={index}><DataTree value={item} depth={depth + 1} inline /></li>)}</ul>;
  }

  const entries = Object.entries(value).filter(([key]) => !(depth === 0 && omit?.includes(key)));
  if (entries.length === 0) return <span className="muted">none</span>;
  if (inline) {
    return (
      <details className="tree-details">
        <summary>{entries.length} field{entries.length === 1 ? '' : 's'}</summary>
        <DataTree value={Object.fromEntries(entries)} depth={depth + 1} />
      </details>
    );
  }
  return (
    <dl className="tree">
      {entries.map(([key, child]) => {
        const nested = !isScalar(child) && !(Array.isArray(child) && child.every(isScalar));
        if (!nested) {
          return (
            <div key={key} className="tree-row">
              <dt>{humanizeKey(key)}</dt>
              <dd><DataTree value={child} depth={depth + 1} /></dd>
            </div>
          );
        }
        const size = Array.isArray(child) ? `${child.length} row${child.length === 1 ? '' : 's'}` : `${Object.keys(child as object).length} fields`;
        return (
          <div key={key} className="tree-row tree-row-nested">
            <dt className="sr-only">{humanizeKey(key)}</dt>
            <dd>
              <details className="tree-details" open={depth < collapseFrom}>
                <summary>{humanizeKey(key)} <span className="count">({size})</span></summary>
                <DataTree value={child} depth={depth + 1} collapseFrom={collapseFrom} />
              </details>
            </dd>
          </div>
        );
      })}
    </dl>
  );
}
