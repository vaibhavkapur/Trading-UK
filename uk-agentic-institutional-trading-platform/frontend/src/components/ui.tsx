import { useId } from 'react';
import type { ReactNode } from 'react';
import type { ApiError } from '../api/client';
import { useSession } from '../auth/SessionContext';
import { DASH, formatLondon } from '../lib/format';
import type { AsyncState } from '../lib/useApi';

// ---------------------------------------------------------------- status

export type Tone = 'good' | 'warn' | 'bad' | 'neutral' | 'info';

const GOOD = new Set(['FILLED', 'RECONCILED', 'PASS', 'OK', 'APPROVE', 'APPROVED', 'EXECUTION_ACCEPTED', 'ACCEPTED', 'SUCCEEDED', 'COMPLETED', 'CONSUMED', 'GREEN', 'CLOSED_NO_ACTION', 'FIXTURE-VERIFIED', 'DEMO-VERIFIED', 'VALID', 'MATCHED', 'ALLOW', 'BALANCED', 'FRESH', 'PASSED', 'EXECUTABLE', 'COMPLETE', 'AVAILABLE_PIT', 'RELEASED']);
const WARN = new Set(['AWAITING_APPROVAL', 'PARTIALLY_FILLED', 'PARTIAL_FILL', 'PENDING_SUBMIT', 'SUBMITTED', 'WARNING', 'DEGRADED', 'UNDER_REVIEW', 'RUNNING', 'QUEUED', 'PENDING', 'HELD', 'PROPOSED', 'RESEARCHING', 'PLANNED', 'OPEN', 'STALE', 'INDICATIVE', 'NEW', 'AMBER', 'SOFT_BREACH', 'ADVISORY', 'INCOMPLETE', 'MEDIUM', 'HIGH']);
const BAD = new Set(['POLICY_REJECTED', 'REJECTED', 'REJECT', 'DENY', 'DENIED', 'FAILED', 'UNKNOWN', 'ESCALATED', 'BREACH', 'HARD_BREACH', 'BLOCKED', 'UNSUPPORTED', 'EXPIRED', 'INVALID', 'ERROR', 'RED', 'UNBALANCED', 'CRITICAL', 'UNREACHABLE']);

export function toneOf(status: string | null | undefined): Tone {
  const key = (status ?? '').toUpperCase();
  if (GOOD.has(key)) return 'good';
  if (WARN.has(key)) return 'warn';
  if (BAD.has(key)) return 'bad';
  return 'neutral';
}

const ICON: Record<Tone, string> = { good: '✓', warn: '!', bad: '✕', neutral: '•', info: 'i' };

/** Status is always text plus a glyph; colour is only reinforcement. */
export function StatusBadge({ status, tone, title }: { status: string | null | undefined; tone?: Tone; title?: string }) {
  const resolved = tone ?? toneOf(status);
  return (
    <span className={`badge badge-${resolved}`} title={title}>
      <span className="badge-icon" aria-hidden="true">{ICON[resolved]}</span>
      {status || DASH}
    </span>
  );
}

export function BoolBadge({ value, yes = 'Yes', no = 'No', yesTone = 'good', noTone = 'bad' }: { value: boolean | null | undefined; yes?: string; no?: string; yesTone?: Tone; noTone?: Tone }) {
  if (value == null) return <span className="muted">{DASH}</span>;
  return <StatusBadge status={value ? yes : no} tone={value ? yesTone : noTone} />;
}

// ---------------------------------------------------------------- layout

export function PageHeader({ title, lede, children }: { title: string; lede?: ReactNode; children?: ReactNode }) {
  return (
    <div className="page-header">
      <div>
        <h1>{title}</h1>
        {lede ? <p className="lede">{lede}</p> : null}
      </div>
      {children ? <div className="page-header-meta">{children}</div> : null}
    </div>
  );
}

export function Panel({ title, actions, children, note, id, wide }: { title: string; actions?: ReactNode; children: ReactNode; note?: ReactNode; id?: string; wide?: boolean }) {
  const headingId = useId();
  return (
    <section className={`panel${wide ? ' panel-wide' : ''}`} aria-labelledby={headingId} id={id}>
      <div className="panel-head">
        <h2 id={headingId}>{title}</h2>
        {actions ? <div className="panel-actions">{actions}</div> : null}
      </div>
      {note ? <p className="panel-note">{note}</p> : null}
      <div className="panel-body">{children}</div>
    </section>
  );
}

export interface StampItem {
  label: string;
  value: ReactNode;
}

/** Data timestamp / units / source / status strip shown with every data set. */
export function DataStamp({ items }: { items: Array<StampItem | null | false | undefined> }) {
  const shown = items.filter((item): item is StampItem => Boolean(item));
  return (
    <dl className="stamp">
      {shown.map((item) => (
        <div key={item.label}>
          <dt>{item.label}</dt>
          <dd>{item.value}</dd>
        </div>
      ))}
    </dl>
  );
}

export function Metric({ label, value, unit, sub, tone }: { label: string; value: ReactNode; unit?: string; sub?: ReactNode; tone?: Tone }) {
  return (
    <div className={`metric${tone ? ` metric-${tone}` : ''}`}>
      <div className="metric-label">{label}</div>
      <div className="metric-value num">
        {value}
        {unit ? <span className="metric-unit"> {unit}</span> : null}
      </div>
      {sub ? <div className="metric-sub">{sub}</div> : null}
    </div>
  );
}

export function MetricRow({ children }: { children: ReactNode }) {
  return <div className="metric-row">{children}</div>;
}

export function Kv({ rows, columns = 1 }: { rows: Array<[string, ReactNode] | null | false | undefined>; columns?: 1 | 2 | 3 }) {
  const shown = rows.filter((row): row is [string, ReactNode] => Boolean(row));
  return (
    <dl className={`kv kv-${columns}`}>
      {shown.map(([label, value]) => (
        <div key={label}>
          <dt>{label}</dt>
          <dd>{value}</dd>
        </div>
      ))}
    </dl>
  );
}

export function Mono({ children, wrap }: { children: ReactNode; wrap?: boolean }) {
  return <code className={`mono${wrap ? ' mono-wrap' : ''}`}>{children}</code>;
}

export function Notice({ tone = 'info', title, children, role }: { tone?: Tone; title?: string; children: ReactNode; role?: 'note' | 'alert' | 'status' }) {
  return (
    <div className={`notice notice-${tone}`} role={role ?? 'note'}>
      <span className="notice-icon" aria-hidden="true">{ICON[tone]}</span>
      <div>
        {title ? <strong className="notice-title">{title} </strong> : null}
        {children}
      </div>
    </div>
  );
}

/** Assumptions / limitations / missing inputs. An empty list is stated, never hidden. */
export function NoteList({ title, items, emptyText, tone }: { title: string; items: ReadonlyArray<string> | null | undefined; emptyText?: string; tone?: Tone }) {
  const list = items ?? [];
  return (
    <div className={`note-list${tone ? ` note-list-${tone}` : ''}`}>
      <h3>{title} <span className="count">({list.length})</span></h3>
      {list.length === 0 ? <p className="muted">{emptyText ?? 'None reported by the API.'}</p> : (
        <ul>
          {list.map((item, index) => <li key={`${index}-${item.slice(0, 24)}`}>{item}</li>)}
        </ul>
      )}
    </div>
  );
}

export function MissingInputs({ items }: { items: ReadonlyArray<string> | null | undefined }) {
  const list = items ?? [];
  if (list.length === 0) return <p className="muted"><span aria-hidden="true">✓ </span>Missing inputs: none reported.</p>;
  return (
    <Notice tone="warn" title={`Missing inputs (${list.length}):`}>
      <ul className="tight">
        {list.map((item) => <li key={item}>{item}</li>)}
      </ul>
    </Notice>
  );
}

// ---------------------------------------------------------------- async states

export function LoadingState({ label, hint }: { label: string; hint?: string }) {
  return (
    <div className="state state-loading" role="status" aria-live="polite">
      <span className="spinner" aria-hidden="true" />
      <span>Loading {label}…</span>
      {hint ? <span className="muted"> {hint}</span> : null}
    </div>
  );
}

export function ErrorState({ error, onRetry, label }: { error: ApiError; onRetry?: () => void; label?: string }) {
  const { signOut } = useSession();
  let advice: string | null = null;
  if (error.unauthenticated) advice = 'The demo session is missing or has expired. Sign in again.';
  else if (error.forbidden) advice = 'The server refused this request for the signed-in role or account. Switch identity to one with the required permission.';
  else if (error.status === 0) advice = 'Check that the offline API is running on 127.0.0.1 and that the dev proxy points at it.';
  else if (error.status >= 500) advice = 'The API reported an internal error. Nothing was changed by this view.';
  return (
    <div className="state state-error" role="alert">
      <p>
        <strong><span aria-hidden="true">✕ </span>Could not load{label ? ` ${label}` : ''}.</strong>{' '}
        <Mono>{error.code}</Mono>{error.status ? ` (HTTP ${error.status})` : ''}: {error.message}
      </p>
      {advice ? <p className="muted">{advice}</p> : null}
      <p className="state-actions">
        {onRetry ? <button type="button" className="btn" onClick={onRetry}>Retry</button> : null}
        {error.unauthenticated ? <button type="button" className="btn" onClick={signOut}>Sign in again</button> : null}
      </p>
    </div>
  );
}

export function EmptyState({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <div className="state state-empty">
      <p><strong>{title}</strong></p>
      {children ? <div className="muted">{children}</div> : null}
    </div>
  );
}

/** Inline error for a failed action (POST). 403s are rendered as a refusal, not a crash. */
export function ActionError({ error }: { error: ApiError | null }) {
  if (!error) return null;
  const reason = typeof error.details.reason_code === 'string' ? error.details.reason_code : null;
  return (
    <div className="state state-error" role="alert">
      <p>
        <strong><span aria-hidden="true">✕ </span>{error.forbidden ? 'Refused by the server' : 'Request failed'}:</strong>{' '}
        <Mono>{error.code}</Mono>{reason ? <> / <Mono>{reason}</Mono></> : null}{error.status ? ` (HTTP ${error.status})` : ''} — {error.message}
      </p>
    </div>
  );
}

export function Async<T>({ state, label, hint, isEmpty, empty, children }: {
  state: AsyncState<T>;
  label: string;
  hint?: string;
  isEmpty?: (data: T) => boolean;
  empty?: ReactNode;
  children: (data: T) => ReactNode;
}) {
  if (state.loading && state.data === null) return <LoadingState label={label} hint={hint} />;
  if (state.error && state.data === null) return <ErrorState error={state.error} onRetry={state.reload} label={label} />;
  if (state.data === null) return <LoadingState label={label} hint={hint} />;
  return (
    <>
      {state.error ? (
        <Notice tone="warn" role="alert" title="Refresh failed:">
          showing the last good response. <Mono>{state.error.code}</Mono> {state.error.message}
        </Notice>
      ) : null}
      {isEmpty?.(state.data) ? (empty ?? <EmptyState title={`No ${label} yet.`} />) : children(state.data)}
    </>
  );
}

export function FetchedAt({ at }: { at: Date | null }) {
  if (!at) return null;
  return <span className="muted">fetched {formatLondon(at.toISOString())} (browser clock)</span>;
}

export function SyntheticTag() {
  return <span className="tag tag-sim">SYNTHETIC</span>;
}

export function Chips({ items, empty = 'none' }: { items: ReadonlyArray<string> | null | undefined; empty?: string }) {
  const list = items ?? [];
  if (list.length === 0) return <span className="muted">{empty}</span>;
  return (
    <ul className="chips">
      {list.map((item) => <li key={item}><code>{item}</code></li>)}
    </ul>
  );
}
