import { useId, useState } from 'react';
import type { FormEvent } from 'react';
import { Link, useParams, useSearchParams } from 'react-router-dom';
import { query } from '../api/client';
import type { AuditEvent, AuditEventsResponse, AuditVerifyResponse, EvidencePackage, Json } from '../api/types';
import { DataTree } from '../components/DataTree';
import { Dialog } from '../components/Dialog';
import { Table } from '../components/Table';
import { Async, Chips, DataStamp, EmptyState, FetchedAt, Kv, Mono, Notice, PageHeader, Panel, StatusBadge } from '../components/ui';
import { formatLondon, shortHash } from '../lib/format';
import { useApi } from '../lib/useApi';
import { PolicyDecisions, ProposalHash } from './Compliance';

const FILTER_KEYS = ['correlation_id', 'object_id', 'object_type', 'action'] as const;
type FilterKey = typeof FILTER_KEYS[number];

export function ChainVerification({ data }: { data: AuditVerifyResponse }) {
  const extras = Object.fromEntries(Object.entries(data.chain).filter(([key]) => !['valid', 'records', 'head_hash'].includes(key))) as { [key: string]: Json };
  return (
    <div data-testid="chain-verification">
      <Kv columns={2} rows={[
        ['Hash chain', <span key="v" data-testid="chain-valid"><StatusBadge status={data.chain.valid ? 'VALID' : 'INVALID'} tone={data.chain.valid ? 'good' : 'bad'} /></span>],
        ['Records verified', <span key="v" data-testid="chain-records">{String(data.chain.records)}</span>],
        ['Chain head hash', <Mono key="v" wrap>{data.chain.head_hash ?? 'none'}</Mono>],
        ['Checkpoint', data.checkpoint ? <>sequence {data.checkpoint.sequence}, head <Mono wrap>{data.checkpoint.head_hash ?? 'none'}</Mono></> : 'none'],
      ]} />
      {Object.keys(extras).length > 0 ? <DataTree value={extras} /> : null}
      <Notice tone="info" title="Stated limits:">{data.limits}</Notice>
    </div>
  );
}

function EventDialog({ event, onClose }: { event: AuditEvent | null; onClose: () => void }) {
  return (
    <Dialog open={event !== null} variant="drawer" title={event ? `Audit event #${event.sequence}` : 'Audit event'} onClose={onClose}>
      {event ? (
        <>
          <Kv rows={[
            ['Sequence', String(event.sequence)],
            ['Event', <Mono key="v">{event.event_id}</Mono>],
            ['Time', formatLondon(event.timestamp, { millis: true })],
            ['Actor', <><Mono>{event.actor}</Mono> ({event.actor_role})</>],
            ['Action', <Mono key="v">{event.action}</Mono>],
            ['Object', <><Mono>{event.object_type}</Mono> <Mono>{event.object_id}</Mono>{event.object_version != null ? ` v${event.object_version}` : ''}</>],
            ['Outcome', <StatusBadge key="v" status={event.outcome} />],
            ['Correlation', <Link key="v" to={`/audit?correlation_id=${encodeURIComponent(event.correlation_id)}`} onClick={onClose}>{event.correlation_id}</Link>],
            ['Causation', event.causation_id ?? 'none'],
            ['Payload hash', <Mono key="v" wrap>{event.payload_hash}</Mono>],
            ['Previous hash', <Mono key="v" wrap>{event.prev_hash}</Mono>],
            ['Integrity hash', <Mono key="v" wrap>{event.integrity_hash}</Mono>],
          ]} />
          <h3>Payload</h3>
          <DataTree value={event.payload} collapseFrom={2} />
        </>
      ) : null}
    </Dialog>
  );
}

export function AuditEventsTable({ events, onOpen, caption }: { events: AuditEvent[]; onOpen: (event: AuditEvent) => void; caption: string }) {
  return (
    <Table<AuditEvent>
      caption={caption}
      dense
      rows={events}
      rowKey={(e) => e.event_id}
      columns={[
        { key: 'seq', header: 'Seq', numeric: true, cell: (e) => <button type="button" className="link-button" onClick={() => onOpen(e)} aria-label={`Open audit event ${e.sequence}`}>{e.sequence}</button> },
        { key: 'time', header: 'Time', cell: (e) => formatLondon(e.timestamp, { millis: true }) },
        { key: 'actor', header: 'Actor (role)', cell: (e) => <><Mono>{e.actor}</Mono> <span className="muted">({e.actor_role})</span></> },
        { key: 'action', header: 'Action', rowHeader: true, cell: (e) => <Mono>{e.action}</Mono> },
        { key: 'object', header: 'Object', cell: (e) => <><span className="muted">{e.object_type}</span> <Mono>{e.object_id}</Mono></> },
        { key: 'outcome', header: 'Outcome', cell: (e) => <StatusBadge status={e.outcome} /> },
        { key: 'corr', header: 'Correlation', cell: (e) => <Mono>{e.correlation_id}</Mono> },
        { key: 'hash', header: 'Integrity hash', cell: (e) => <span title={e.integrity_hash}><Mono>{shortHash(e.integrity_hash, 8)}</Mono></span> },
      ]}
    />
  );
}

export function AuditTrail() {
  const [params, setParams] = useSearchParams();
  const applied: Record<FilterKey, string> = {
    correlation_id: params.get('correlation_id') ?? '',
    object_id: params.get('object_id') ?? '',
    object_type: params.get('object_type') ?? '',
    action: params.get('action') ?? '',
  };
  const limit = Number(params.get('limit') ?? '200') || 200;
  const after = Number(params.get('after') ?? '0') || 0;
  const [draft, setDraft] = useState(applied);
  const [open, setOpen] = useState<AuditEvent | null>(null);
  const ids: Record<FilterKey, string> = { correlation_id: useId(), object_id: useId(), object_type: useId(), action: useId() };
  const events = useApi<AuditEventsResponse>(`/audit/events${query({ ...applied, after: after || null, limit })}`);
  const verify = useApi<AuditVerifyResponse>('/audit/verify');
  const filtered = FILTER_KEYS.some((key) => applied[key] !== '');

  function apply(event: FormEvent) {
    event.preventDefault();
    const next = new URLSearchParams();
    for (const key of FILTER_KEYS) if (draft[key].trim()) next.set(key, draft[key].trim());
    setParams(next);
  }

  function clear() {
    setDraft({ correlation_id: '', object_id: '', object_type: '', action: '' });
    setParams(new URLSearchParams());
  }

  function page(nextAfter: number) {
    const next = new URLSearchParams(params);
    if (nextAfter > 0) next.set('after', String(nextAfter));
    else next.delete('after');
    setParams(next);
  }

  const workflowCorrelation = applied.correlation_id.startsWith('wf-') ? applied.correlation_id : null;

  return (
    <>
      <PageHeader title="Audit Trail" lede="Append-only, hash-chained audit events for every decision and state change in the simulation.">
        <FetchedAt at={events.fetchedAt} />
        <button type="button" className="btn" onClick={() => { events.reload(); verify.reload(); }}>Refresh and re-verify</button>
      </PageHeader>
      <div className="grid">
        <Panel title="Hash-chain verification" wide note="The server recomputes every record's integrity hash from its predecessor.">
          <Async state={verify} label="chain verification">{(data) => <ChainVerification data={data} />}</Async>
        </Panel>
        <Panel title="Audit events" wide>
          <form className="form form-inline" onSubmit={apply} aria-label="Filter audit events">
            {FILTER_KEYS.map((key) => (
              <div className="field" key={key}>
                <label htmlFor={ids[key]}>{key.replace(/_/g, ' ')}</label>
                <input id={ids[key]} value={draft[key]} maxLength={120} onChange={(e) => setDraft((d) => ({ ...d, [key]: e.target.value }))} placeholder={key === 'action' ? 'e.g. proposal.approval' : key === 'object_type' ? 'e.g. order' : ''} />
              </div>
            ))}
            <div className="btn-row">
              <button type="submit" className="btn btn-primary">Apply filters</button>
              <button type="button" className="btn" onClick={clear} disabled={!filtered && after === 0}>Clear</button>
            </div>
          </form>
          {workflowCorrelation ? <p><Link to={`/audit/evidence/${encodeURIComponent(workflowCorrelation)}`}>Open the evidence package for workflow {workflowCorrelation}</Link></p> : null}
          <Async
            state={events}
            label="audit events"
            isEmpty={(d) => d.items.length === 0}
            empty={<EmptyState title={filtered ? 'No audit events match these filters.' : 'No audit events after this point.'}>{filtered ? 'Check the identifier, or clear the filters.' : null}</EmptyState>}
          >
            {(data) => (
              <>
                <DataStamp items={[
                  { label: 'Showing', value: `${data.items.length} events (sequence ${data.items[0]?.sequence} to ${data.items[data.items.length - 1]?.sequence})` },
                  { label: 'Times', value: 'scenario clock, London' },
                  { label: 'Scope', value: data.scope },
                ]} />
                <AuditEventsTable events={data.items} onOpen={setOpen} caption={`Audit events${filtered ? ' (filtered)' : ''}`} />
                <div className="btn-row">
                  <button type="button" className="btn" onClick={() => page(0)} disabled={after === 0}>First page</button>
                  <button type="button" className="btn" onClick={() => page(data.next_after)} disabled={data.items.length < data.limit}>Next page (after #{data.next_after})</button>
                </div>
              </>
            )}
          </Async>
        </Panel>
      </div>
      <EventDialog event={open} onClose={() => setOpen(null)} />
    </>
  );
}

export function EvidencePackageView() {
  const { workflowId = '' } = useParams();
  const state = useApi<EvidencePackage>(`/workflows/${encodeURIComponent(workflowId)}/evidence-package`);
  const [open, setOpen] = useState<AuditEvent | null>(null);
  return (
    <>
      <PageHeader title="Evidence package" lede={`Everything recorded for workflow ${workflowId}: request, role outputs, evidence, proposal, orders, post-trade and the audit timeline.`}>
        <Link to="/audit" className="btn">Back to audit trail</Link>
        <Link to={`/copilot?wf=${encodeURIComponent(workflowId)}`} className="btn">Open workflow</Link>
      </PageHeader>
      <Async state={state} label="evidence package">
        {(pkg) => (
          <div className="grid">
            <Panel title="Package" wide>
              <DataStamp items={[
                { label: 'Workflow state', value: <StatusBadge status={pkg.workflow.state} /> },
                { label: 'Started', value: formatLondon(pkg.workflow.created_at) },
                { label: 'Mode', value: <StatusBadge status={pkg.mode} tone="info" /> },
                { label: 'Audit chain (this package)', value: <span data-testid="package-chain"><StatusBadge status={pkg.audit_chain.valid ? 'VALID' : 'INVALID'} tone={pkg.audit_chain.valid ? 'good' : 'bad'} /></span> },
                { label: 'Records', value: String(pkg.audit_chain.records) },
              ]} />
              <Notice tone="info">{pkg.disclaimer}</Notice>
              <Kv rows={[
                ['Package hash', <Mono key="v" wrap>{pkg.package_hash}</Mono>],
                ['Request', pkg.workflow.request],
                ['Requested by', <Mono key="v">{pkg.workflow.created_by}</Mono>],
                ['Role outputs', Object.keys(pkg.agent_outputs).join(', ') || 'none'],
              ]} />
            </Panel>
            <Panel title="Proposal and policy decisions" wide>
              {pkg.proposal ? (
                <>
                  <p>Proposal <Link to={`/compliance/proposals/${encodeURIComponent(pkg.proposal.proposal.proposal_id)}`}>{pkg.proposal.proposal.proposal_id}</Link> <StatusBadge status={pkg.proposal.status} /></p>
                  <ProposalHash hash={pkg.proposal.proposal_hash} />
                  <PolicyDecisions decisions={pkg.proposal.policy_decisions} />
                </>
              ) : <EmptyState title="The workflow has no proposal." />}
            </Panel>
            <Panel title={`Evidence items (${pkg.evidence.length})`} wide note="Each item carries its claims, limitations, the time it was effective and available, and a checksum.">
              {pkg.evidence.length === 0 ? <EmptyState title="No evidence items were recorded." /> : (
                <Table
                  caption="Evidence items"
                  hideCaption
                  dense
                  rows={pkg.evidence}
                  rowKey={(e) => e.evidence_id}
                  columns={[
                    { key: 'id', header: 'Evidence', rowHeader: true, cell: (e) => <Mono>{e.evidence_id}</Mono> },
                    { key: 'kind', header: 'Kind', cell: (e) => e.kind },
                    { key: 'claims', wrap: true, header: 'Claims', cell: (e) => <ul className="tight">{e.claims.map((c) => <li key={c}>{c}</li>)}</ul> },
                    { key: 'eff', header: 'Effective', cell: (e) => formatLondon(e.effective_time) },
                    { key: 'avail', header: 'Available', cell: (e) => formatLondon(e.availability_time) },
                    { key: 'lim', wrap: true, header: 'Limitations', cell: (e) => (e.limitations.length === 0 ? <span className="muted">none stated</span> : <details className="tree-details"><summary>{e.limitations.length}</summary><ul className="tight">{e.limitations.map((l) => <li key={l}>{l}</li>)}</ul></details>) },
                    { key: 'sum', header: 'Checksum', cell: (e) => <span title={e.checksum}><Mono>{shortHash(e.checksum, 8)}</Mono></span> },
                  ]}
                />
              )}
            </Panel>
            <Panel title="Orders" note="Orders created from the approved proposal.">
              {pkg.orders.length === 0 ? <EmptyState title="No orders in this package.">The proposal was not approved, or was rejected by the policy gate.</EmptyState> : (
                <ul className="tight">
                  {pkg.orders.map((o) => (
                    <li key={o.order.order_id}>
                      <Link to={`/trading?order=${encodeURIComponent(o.order.order_id)}`}>{o.order.order_id}</Link> <StatusBadge status={o.order.status} /> · {o.fills.length} fills · {o.execution_reports.length} execution reports
                    </li>
                  ))}
                </ul>
              )}
            </Panel>
            <Panel title="Post-trade records">
              <DataTree value={pkg.post_trade} collapseFrom={0} />
            </Panel>
            <Panel title={`Domain events (${pkg.events.length})`} wide>
              {pkg.events.length === 0 ? <EmptyState title="No domain events." /> : (
                <Table
                  caption="Domain events"
                  hideCaption
                  dense
                  rows={pkg.events}
                  rowKey={(e) => e.event_id}
                  columns={[
                    { key: 'at', header: 'Occurred', cell: (e) => formatLondon(e.occurred_at, { millis: true }) },
                    { key: 'type', header: 'Event', rowHeader: true, cell: (e) => e.event_type },
                    { key: 'agg', header: 'Aggregate', cell: (e) => <><Mono>{e.aggregate_id}</Mono> v{e.aggregate_version}</> },
                    { key: 'payload', wrap: true, header: 'Payload', cell: (e) => <DataTree value={e.payload} inline /> },
                  ]}
                />
              )}
            </Panel>
            <Panel title={`Audit timeline (${pkg.audit_timeline.length})`} wide>
              {pkg.audit_timeline.length === 0 ? <EmptyState title="No audit events for this workflow." /> : <AuditEventsTable events={pkg.audit_timeline} onOpen={setOpen} caption="Audit timeline of the workflow" />}
              <div className="toolbar muted"><span>Roles that ran:</span> <Chips items={pkg.workflow.agent?.roles ?? []} /></div>
            </Panel>
          </div>
        )}
      </Async>
      <EventDialog event={open} onClose={() => setOpen(null)} />
    </>
  );
}
