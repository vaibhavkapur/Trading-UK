import { useId, useState } from 'react';
import type { FormEvent } from 'react';
import { Link } from 'react-router-dom';
import type { Page, SurveillanceCase } from '../api/types';
import { PERMISSIONS, useSession } from '../auth/SessionContext';
import { DataTree } from '../components/DataTree';
import { Dialog } from '../components/Dialog';
import { Table } from '../components/Table';
import { ActionError, Async, Chips, DataStamp, EmptyState, FetchedAt, Kv, Mono, Notice, PageHeader, Panel, StatusBadge } from '../components/ui';
import { useAnnounce } from '../lib/Announcer';
import { formatLondon } from '../lib/format';
import { useApi, useMutation } from '../lib/useApi';
import { str, strings } from './shared';

const DISPOSITIONS = [
  { value: 'UNDER_REVIEW', label: 'Under review' },
  { value: 'CLOSED_NO_ACTION', label: 'Closed — no action' },
  { value: 'ESCALATED', label: 'Escalated' },
];

export const CASE_DISCLAIMER = 'A surveillance case is a review flag raised by a detector on simulated order events. It is not a finding of misconduct or of unlawful conduct.';

function ReviewForm({ item, onReviewed }: { item: SurveillanceCase; onReviewed: () => void }) {
  const { can, session } = useSession();
  const announce = useAnnounce();
  const [disposition, setDisposition] = useState('UNDER_REVIEW');
  const [note, setNote] = useState('');
  const [touched, setTouched] = useState(false);
  const dispositionId = useId();
  const noteId = useId();
  const errorId = useId();
  const mutation = useMutation<{ disposition: string; note: string }, SurveillanceCase>(`/surveillance/cases/${encodeURIComponent(item.case_id)}/reviews`);
  const valid = note.trim().length >= 3;

  if (!can(PERMISSIONS.surveillanceReview)) {
    return (
      <Notice tone="info" title="Review form hidden:">
        only a surveillance reviewer (<code>{PERMISSIONS.surveillanceReview}</code>) can record a disposition. Signed in as <code>{session?.role}</code>.
      </Notice>
    );
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    setTouched(true);
    if (!valid) return;
    const result = await mutation.run({ disposition, note: note.trim() });
    if (result) {
      announce(`Case ${item.case_id} review recorded: ${str(result.status) ?? disposition}.`);
      setNote('');
      setTouched(false);
      onReviewed();
    } else {
      announce('The review was refused by the server.');
    }
  }

  return (
    <form className="form" onSubmit={(e) => { void submit(e); }} noValidate aria-label={`Review case ${item.case_id}`}>
      <label htmlFor={dispositionId}>Disposition</label>
      <select id={dispositionId} value={disposition} onChange={(e) => setDisposition(e.target.value)}>
        {DISPOSITIONS.map((d) => <option key={d.value} value={d.value}>{d.label} ({d.value})</option>)}
      </select>
      <label htmlFor={noteId}>Review note (required, recorded in the audit trail)</label>
      <textarea id={noteId} rows={3} maxLength={2000} value={note} onChange={(e) => setNote(e.target.value)} aria-invalid={touched && !valid} aria-describedby={touched && !valid ? errorId : undefined} required />
      {touched && !valid ? <p id={errorId} className="field-error" role="alert">A note of at least 3 characters is required.</p> : null}
      <div className="btn-row">
        <button type="submit" className="btn btn-primary" disabled={mutation.pending}>{mutation.pending ? 'Recording…' : 'Record review'}</button>
      </div>
      <ActionError error={mutation.error} />
    </form>
  );
}

export function CaseDetail({ item, onReviewed }: { item: SurveillanceCase; onReviewed: () => void }) {
  return (
    <div className="case">
      <Notice tone="warn" title="Review flag only:">{str(item.disclaimer) ?? CASE_DISCLAIMER}</Notice>
      <DataStamp items={[
        { label: 'Status', value: <StatusBadge status={str(item.status) ?? 'OPEN'} /> },
        { label: 'Opened', value: formatLondon(str(item.created_at)) },
        { label: 'Updated', value: formatLondon(str(item.updated_at)) },
        { label: 'Source', value: 'surveillance engine on simulated order events (synthetic)' },
      ]} />
      <Kv columns={2} rows={[
        ['Case', <Mono key="v">{item.case_id}</Mono>],
        ['Indicator', str(item.indicator) ?? ''],
        ['Rule', <><Mono>{str(item.rule_id)}</Mono> v{str(item.rule_version)}</>],
        ['Account', <Mono key="v">{str(item.account_id) ?? 'not scoped'}</Mono>],
        ['Evidence hash', <Mono key="v" wrap>{str(item.evidence_hash)}</Mono>],
        ['Disposition', str(item.disposition) ?? 'none yet'],
        ['Reviewer', str(item.reviewer_id) ?? 'none yet'],
        ['Review note', str(item.review_note) ?? 'none yet'],
      ]} />
      <h3>Evidence: referenced order events</h3>
      <Chips items={strings(item.event_refs)} empty="No event references." />
      <h3>Evidence: detector summary</h3>
      {item.summary && Object.keys(item.summary).length > 0 ? <DataTree value={item.summary} collapseFrom={2} /> : <p className="muted">The detector attached no summary.</p>}
      <p><Link to={`/audit?object_id=${encodeURIComponent(item.case_id)}`}>Audit trail of this case</Link></p>
      <h3>Human review</h3>
      <ReviewForm item={item} onReviewed={onReviewed} />
    </div>
  );
}

interface ReplayResult { cases_opened: string[]; cases_total: number; events_replayed: number }

/**
 * Dev-only control: replays the clearly synthetic self-match order lifecycle through the detectors so
 * the review workflow can be demonstrated. It touches no order, ledger or limit state.
 */
export function SyntheticReplay({ onReplayed }: { onReplayed: () => void }) {
  const { can } = useSession();
  const announce = useAnnounce();
  const replay = useMutation<Record<string, never>, ReplayResult>('/dev/surveillance/replay-synthetic');
  if (!can(PERMISSIONS.surveillanceReview)) return null;
  async function run() {
    const result = await replay.run({});
    if (result) {
      announce(result.cases_opened.length > 0
        ? `Synthetic scenario replayed: ${result.cases_opened.length} review case opened.`
        : 'Synthetic scenario replayed: no new case (the same evidence was already on file).');
      onReplayed();
    } else {
      announce('The synthetic replay was refused by the server.');
    }
  }
  return (
    <div className="toolbar">
      <button type="button" className="btn" onClick={() => { void run(); }} disabled={replay.pending}>
        {replay.pending ? 'Replaying…' : 'Replay synthetic self-match scenario (dev)'}
      </button>
      <span className="muted">
        Feeds {replay.result ? replay.result.events_replayed : 'four'} synthetic order events to the detectors.
        {replay.result ? ` Opened ${replay.result.cases_opened.length} new case(s); ${replay.result.cases_total} on file. Replaying again opens none.` : ' No real orders are involved.'}
      </span>
      {replay.error ? <ActionError error={replay.error} /> : null}
    </div>
  );
}

export function MarketSurveillance() {
  const [status, setStatus] = useState('ALL');
  const [openId, setOpenId] = useState<string | null>(null);
  const cases = useApi<Page<SurveillanceCase>>(`/surveillance/cases${status === 'ALL' ? '' : `?status=${status}`}`);
  const selected = cases.data?.items.find((c) => c.case_id === openId) ?? null;
  return (
    <>
      <PageHeader title="Market Surveillance" lede="Review cases raised by the surveillance detectors on simulated order lifecycle events.">
        <FetchedAt at={cases.fetchedAt} />
        <button type="button" className="btn" onClick={cases.reload} disabled={cases.refreshing}>Refresh</button>
      </PageHeader>
      <Notice tone="warn" title="Not a finding of misconduct.">{CASE_DISCLAIMER}</Notice>
      <SyntheticReplay onReplayed={cases.reload} />
      <div className="grid">
        <Panel title="Cases" wide>
          <div className="toolbar">
            <label className="field-inline">Status
              <select value={status} onChange={(e) => setStatus(e.target.value)}>
                <option value="ALL">All</option>
                <option value="OPEN">OPEN</option>
                {DISPOSITIONS.map((d) => <option key={d.value} value={d.value}>{d.value}</option>)}
              </select>
            </label>
          </div>
          <Async
            state={cases}
            label="surveillance cases"
            isEmpty={(page) => page.items.length === 0}
            empty={(
              <EmptyState title={status === 'ALL' ? 'No surveillance cases.' : `No cases with status ${status}.`}>
                <p>The detectors run after each terminal order event. None has raised a case for the accounts of this identity, so there is nothing to review.</p>
                <p>When a case is raised it appears here with its rule, indicator, evidence hash and referenced events, and a reviewer can record a disposition.</p>
              </EmptyState>
            )}
          >
            {(page) => (
              <Table<SurveillanceCase>
                caption={`Surveillance cases (${page.total})`}
                rows={page.items}
                rowKey={(c) => c.case_id}
                columns={[
                  { key: 'id', header: 'Case', rowHeader: true, cell: (c) => <button type="button" className="link-button" onClick={() => setOpenId(c.case_id)} aria-label={`Open case ${c.case_id}`}>{c.case_id}</button> },
                  { key: 'status', header: 'Status', cell: (c) => <StatusBadge status={str(c.status) ?? 'OPEN'} /> },
                  { key: 'ind', header: 'Indicator', cell: (c) => str(c.indicator) },
                  { key: 'rule', header: 'Rule', cell: (c) => <><Mono>{str(c.rule_id)}</Mono> v{str(c.rule_version)}</> },
                  { key: 'events', header: 'Events', numeric: true, cell: (c) => String(strings(c.event_refs).length) },
                  { key: 'opened', header: 'Opened', cell: (c) => formatLondon(str(c.created_at)) },
                  { key: 'reviewer', header: 'Reviewer', cell: (c) => str(c.reviewer_id) ?? <span className="muted">unreviewed</span> },
                ]}
              />
            )}
          </Async>
        </Panel>
      </div>
      <Dialog open={selected !== null} variant="drawer" title={selected ? `Case ${selected.case_id}` : 'Case'} onClose={() => setOpenId(null)}>
        {selected ? <CaseDetail item={selected} onReviewed={cases.reload} /> : null}
      </Dialog>
    </>
  );
}
