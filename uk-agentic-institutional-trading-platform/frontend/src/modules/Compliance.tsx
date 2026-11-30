import { useEffect, useId, useState } from 'react';
import type { FormEvent } from 'react';
import { Link, useLocation, useParams } from 'react-router-dom';
import type { ApprovalResult, ControlsResponse, KillSwitchState, Page, PolicyDecision, PolicyFinding, ProposalListItem, ProposalView, ReservationSummary, Workflow } from '../api/types';
import { PERMISSIONS, useSession } from '../auth/SessionContext';
import { DataTree } from '../components/DataTree';
import { Dialog } from '../components/Dialog';
import { Table } from '../components/Table';
import { ActionError, Async, Chips, DataStamp, EmptyState, FetchedAt, Kv, Mono, NoteList, Notice, PageHeader, Panel, StatusBadge } from '../components/ui';
import { useAnnounce } from '../lib/Announcer';
import { formatLondon, formatMoney, formatPrice, formatQuantity } from '../lib/format';
import { useSystem } from '../lib/SystemContext';
import { useApi, useMutation } from '../lib/useApi';

// ---------------------------------------------------------------- shared proposal views

export function failingFindings(decisions: PolicyDecision[]): PolicyFinding[] {
  return decisions.flatMap((d) => d.findings.filter((f) => !f.passed));
}

export function FindingsTable({ decision }: { decision: PolicyDecision }) {
  return (
    <Table<PolicyFinding>
      caption={`Policy findings — stage ${decision.stage}, decision ${decision.decision_id} (${decision.findings.length} rules)`}
      dense
      rows={decision.findings}
      rowKey={(f, i) => `${f.rule_id}-${i}`}
      rowClassName={(f) => (f.passed ? undefined : 'row-bad')}
      columns={[
        { key: 'result', header: 'Result', cell: (f) => <StatusBadge status={f.passed ? 'PASS' : 'FAIL'} tone={f.passed ? 'good' : 'bad'} /> },
        { key: 'rule', header: 'Rule', rowHeader: true, cell: (f) => <Mono>{f.rule_id}</Mono> },
        { key: 'code', header: 'Reason code', cell: (f) => <Mono>{f.reason_code}</Mono> },
        { key: 'observed', wrap: true, header: 'Observed', cell: (f) => f.observed ?? <span className="muted">not stated</span> },
        { key: 'limit', wrap: true, header: 'Limit', cell: (f) => f.limit ?? <span className="muted">no numeric limit</span> },
        { key: 'message', wrap: true, header: 'Rule text', cell: (f) => f.message },
      ]}
    />
  );
}

export function PolicyDecisions({ decisions }: { decisions: PolicyDecision[] }) {
  if (decisions.length === 0) return <EmptyState title="No policy decision is recorded for this proposal." />;
  return (
    <>
      {decisions.map((decision) => {
        const failed = decision.findings.filter((f) => !f.passed);
        return (
          <div key={decision.decision_id} className="decision">
            <DataStamp items={[
              { label: 'Stage', value: decision.stage },
              { label: 'Gate result', value: <StatusBadge status={decision.result} /> },
              { label: 'Decided', value: formatLondon(decision.decided_at) },
              { label: 'Policy', value: <Mono>{decision.policy_version}</Mono> },
              { label: 'Rules', value: `${decision.findings.length - failed.length} passed · ${failed.length} failed` },
            ]} />
            {failed.length > 0 ? (
              <Notice tone="bad" title="Failing reason codes:" role="note">
                <ul className="chips" aria-label={`Failing reason codes for decision ${decision.decision_id}`}>
                  {failed.map((f) => <li key={f.rule_id}><code>{f.reason_code}</code></li>)}
                </ul>
              </Notice>
            ) : null}
            <FindingsTable decision={decision} />
          </div>
        );
      })}
    </>
  );
}

/** The exact, immutable terms the proposal hash covers. */
export function ProposalTerms({ view }: { view: ProposalView }) {
  const p = view.proposal;
  const env = p.routing_envelope;
  return (
    <>
      <Table
        caption="Order legs (exact terms)"
        rows={p.legs}
        rowKey={(leg) => leg.leg_id}
        columns={[
          { key: 'leg', header: 'Leg', rowHeader: true, cell: (leg) => <Mono>{leg.leg_id}</Mono> },
          { key: 'inst', header: 'Instrument', cell: (leg) => <Mono>{leg.instrument_id}</Mono> },
          { key: 'side', header: 'Side', cell: (leg) => <span className={`side side-${leg.side.toLowerCase()}`}>{leg.side}</span> },
          { key: 'qty', header: 'Quantity', numeric: true, cell: (leg) => formatQuantity(leg.quantity) },
          { key: 'type', header: 'Order type', cell: (leg) => leg.order_type },
          { key: 'limit', wrap: true, header: 'Limit price', numeric: true, cell: (leg) => (leg.limit_price ? formatPrice(leg.limit_price, leg.quote_unit) : 'none (market)') },
          { key: 'settle', header: 'Settles in', cell: (leg) => leg.settlement_currency },
        ]}
      />
      <Kv columns={2} rows={[
        ['Proposal', <Mono key="v">{p.proposal_id}</Mono>],
        ['Version', String(p.version)],
        ['Account', <Mono key="v">{p.account_id}</Mono>],
        ['Portfolio', <Mono key="v">{p.portfolio_id}</Mono>],
        ['Proposer', <Mono key="v">{p.proposer_id}</Mono>],
        ['Created', formatLondon(p.created_at)],
        ['Expires', formatLondon(p.expires_at)],
        ['Execution mode', <StatusBadge key="v" status={p.mode} tone="info" />],
        ['Estimated notional', <span key="v" data-testid="terms-notional">{formatMoney(p.estimated_notional_base, 'GBP')}</span>],
        ['Estimated explicit costs', formatMoney(p.estimated_costs_base, 'GBP')],
        ['Policy version', <Mono key="v">{p.policy_version}</Mono>],
        ['Market snapshot', <><Mono>{p.snapshot_id}</Mono> <span className="muted">hash</span> <Mono wrap>{p.snapshot_hash}</Mono></>],
        ['Correlation', <Mono key="v">{p.correlation_id}</Mono>],
        ['Rationale', p.rationale || 'none given'],
      ]} />
      <h3>Routing envelope (bounds the execution service may not exceed)</h3>
      <Kv columns={2} rows={[
        ['Eligible venues', env.eligible_venues.join(', ') || 'none'],
        ['Eligible brokers', (env.eligible_brokers ?? []).join(', ') || 'none'],
        ['Max quantity', formatQuantity(env.max_quantity)],
        ['Max notional', formatMoney(env.max_notional_base, 'GBP')],
        ['Max cost', formatMoney(env.max_cost_base, 'GBP')],
        ['Limit price bound', env.limit_price_bound ? formatPrice(env.limit_price_bound, p.legs[0]?.quote_unit) : 'none'],
        ['Envelope expires', formatLondon(env.expires_at)],
      ]} />
      <div className="cols-2">
        <NoteList title="Proposal assumptions" items={p.assumptions} />
        <div className="note-list">
          <h3>Evidence ids <span className="count">({p.evidence_ids.length})</span></h3>
          <Chips items={p.evidence_ids} empty="No evidence attached (manual ticket)." />
        </div>
      </div>
    </>
  );
}

export function ProposalHash({ hash }: { hash: string }) {
  return (
    <div className="hash-box">
      <span className="hash-label">Proposal hash (SHA-256 of the exact terms)</span>
      <code className="mono mono-wrap hash-value" data-testid="proposal-hash">{hash}</code>
      <span className="muted">An approval is bound to this hash. If any term changed, the hash changes and the server refuses the approval.</span>
    </div>
  );
}

// ---------------------------------------------------------------- proposal review

type Decision = 'APPROVE' | 'REJECT';

function DecisionForm({ view, onDecided }: { view: ProposalView; onDecided: (result: ApprovalResult) => void }) {
  const { can, session } = useSession();
  const announce = useAnnounce();
  const { reloadHealth } = useSystem();
  const [note, setNote] = useState('');
  const [pending, setPending] = useState<Decision | null>(null);
  const noteId = useId();
  const proposalId = view.proposal.proposal_id;
  const mutation = useMutation<{ decision: Decision; proposal_hash: string; note: string | null }, ApprovalResult>(`/proposals/${proposalId}/approvals`);
  const allowed = can(PERMISSIONS.proposalApprove);
  const awaiting = view.status === 'AWAITING_APPROVAL';
  const own = session?.user_id === view.proposal.proposer_id;

  async function confirm() {
    if (!pending) return;
    const decision = pending;
    // The hash sent is exactly the hash displayed on this screen.
    const result = await mutation.run({ decision, proposal_hash: view.proposal_hash, note: note.trim() || null });
    setPending(null);
    if (result) {
      announce(`Decision ${decision} recorded for ${proposalId}. Proposal status ${result.proposal.status}.`);
      reloadHealth();
      onDecided(result);
    } else {
      announce(`Decision ${decision} was refused by the server.`);
    }
  }

  if (!awaiting) {
    return <Notice tone="info">This proposal is <strong>{view.status}</strong>; no approval decision can be taken on it.</Notice>;
  }
  if (!allowed) {
    return (
      <Notice tone="warn" title="Approval controls hidden:">
        your role (<code>{session?.role}</code>) does not hold <code>{PERMISSIONS.proposalApprove}</code>. Sign in as an independent approver to decide.
      </Notice>
    );
  }
  return (
    <div className="decision-form">
      {own ? <Notice tone="warn">You created this proposal. The server requires an independent approver and will refuse a self-approval.</Notice> : null}
      <label htmlFor={noteId}>Approval note (optional, stored in the audit trail)</label>
      <textarea id={noteId} rows={2} maxLength={1000} value={note} onChange={(e) => setNote(e.target.value)} />
      <div className="btn-row">
        <button type="button" className="btn btn-primary" onClick={() => setPending('APPROVE')} disabled={mutation.pending}>Approve exact terms…</button>
        <button type="button" className="btn btn-danger" onClick={() => setPending('REJECT')} disabled={mutation.pending}>Reject…</button>
      </div>
      <ActionError error={mutation.error} />
      <Dialog
        open={pending !== null}
        role="alertdialog"
        title={pending === 'APPROVE' ? 'Confirm approval of the exact terms' : 'Confirm rejection'}
        onClose={() => setPending(null)}
        description={pending === 'APPROVE'
          ? 'Approving hands these exact terms to the in-process paper execution service. This is a simulation: no real order is sent.'
          : 'Rejecting closes the proposal. No order is created.'}
        footer={(
          <>
            <button type="button" className="btn" onClick={() => setPending(null)} data-autofocus>Cancel</button>
            <button type="button" className={pending === 'APPROVE' ? 'btn btn-primary' : 'btn btn-danger'} onClick={() => { void confirm(); }} disabled={mutation.pending}>
              {mutation.pending ? 'Submitting…' : pending === 'APPROVE' ? 'Approve this hash' : 'Reject this proposal'}
            </button>
          </>
        )}
      >
        <Kv rows={[
          ['Proposal', <Mono key="v">{proposalId}</Mono>],
          ['Terms', view.proposal.legs.map((leg) => `${leg.side} ${formatQuantity(leg.quantity)} ${leg.instrument_id} ${leg.order_type}${leg.limit_price ? ` @ ${formatPrice(leg.limit_price, leg.quote_unit)}` : ''}`).join('; ')],
          ['Estimated notional', formatMoney(view.proposal.estimated_notional_base, 'GBP')],
          ['Hash to be sent', <Mono key="v" wrap>{view.proposal_hash}</Mono>],
          ['Note', note.trim() || 'none'],
        ]} />
      </Dialog>
    </div>
  );
}

function ApprovalOutcome({ result }: { result: ApprovalResult }) {
  return (
    <Notice tone={result.approval.decision === 'APPROVE' ? 'good' : 'info'} role="status" title={`Decision recorded: ${result.approval.decision}.`}>
      <Kv rows={[
        ['Approval', <Mono key="v">{result.approval.approval_id}</Mono>],
        ['Approved hash', <Mono key="v" wrap>{result.approval.proposal_hash}</Mono>],
        ['Proposal status', <StatusBadge key="v" status={result.proposal.status} />],
        result.execution ? ['Paper execution', <><StatusBadge status={result.execution.status} /> command <Mono>{result.execution.command_id}</Mono></>] : null,
        result.execution ? ['Orders', result.execution.order_ids.length === 0 ? 'none' : (
          <ul className="tight">
            {result.execution.order_ids.map((id) => <li key={id}><Link to={`/trading?order=${encodeURIComponent(id)}`}>{id}</Link></li>)}
          </ul>
        )] : null,
      ]} />
    </Notice>
  );
}

export function ProposalReview() {
  const { proposalId = '' } = useParams();
  const state = useApi<ProposalView>(`/proposals/${encodeURIComponent(proposalId)}`);
  const workflowId = state.data?.workflow_id ?? null;
  const workflow = useApi<Workflow>(workflowId ? `/workflows/${encodeURIComponent(workflowId)}` : null);
  const [outcome, setOutcome] = useState<ApprovalResult | null>(null);
  const view = outcome?.proposal ?? state.data;

  return (
    <>
      <PageHeader title="Proposal review" lede="Review the exact terms, the proposal hash and every policy finding before deciding.">
        <Link to="/compliance" className="btn">Back to approval queue</Link>
      </PageHeader>
      <Async state={state} label="proposal">
        {() => (view ? (
          <div className="grid">
            <Panel title="Exact terms" wide>
              <DataStamp items={[
                { label: 'Status', value: <span data-testid="proposal-status"><StatusBadge status={view.status} /></span> },
                { label: 'Created', value: formatLondon(view.proposal.created_at) },
                { label: 'Expires', value: formatLondon(view.proposal.expires_at) },
                { label: 'Units', value: 'limit price in the leg quote unit (GBX = pence); notional and costs in GBP' },
                { label: 'Source', value: 'GET /v1/proposals/{id} (synthetic)' },
              ]} />
              <ProposalHash hash={view.proposal_hash} />
              <ProposalTerms view={view} />
            </Panel>
            <Panel title="Policy findings (authoritative, deterministic gate)" wide note="Every rule evaluated by the policy gate, with the observed value against its limit. Limits are illustrative, not regulatory thresholds.">
              <PolicyDecisions decisions={view.policy_decisions} />
            </Panel>
            <Panel title="Compliance explanation — ADVISORY" wide note="Written by the compliance role of the copilot. It explains the gate result; it cannot approve, override or change it.">
              {!view.workflow_id ? <EmptyState title="No advisory explanation.">This proposal came from a manual ticket, not a copilot workflow, so no compliance explanation was produced.</EmptyState> : (
                <Async state={workflow} label="compliance explanation">
                  {(wf) => {
                    const explanation = wf.outputs.ComplianceExplanation;
                    if (!explanation) return <EmptyState title="The workflow has no ComplianceExplanation output." />;
                    return (
                      <>
                        <p><StatusBadge status="ADVISORY ONLY" tone="warn" /> authoritative gate result: <StatusBadge status={String(explanation.authoritative_result ?? '')} /></p>
                        <p>{String(explanation.explanation ?? '')}</p>
                        <div className="cols-2">
                          <NoteList title="Observed" items={explanation.observed} />
                          <NoteList title="Interpretations" items={explanation.interpretations} />
                        </div>
                        <h3>Themes (educational mapping)</h3>
                        <DataTree value={explanation.themes} />
                      </>
                    );
                  }}
                </Async>
              )}
            </Panel>
            <Panel title="Decision" wide note="Approve or reject after reviewing the terms and findings above. The request sends the displayed proposal hash; the server compares it with the proposal on record.">
              {outcome ? <ApprovalOutcome result={outcome} /> : <DecisionForm view={view} onDecided={(r) => { setOutcome(r); state.reload(); }} />}
              {view.approval && !outcome ? (
                <Kv columns={2} rows={[
                  ['Recorded decision', <StatusBadge key="v" status={view.approval.decision} />],
                  ['Approver', <><Mono>{view.approval.approver_id}</Mono> ({view.approval.approver_role})</>],
                  ['Decided', formatLondon(view.approval.decided_at)],
                  ['Approved hash', <Mono key="v" wrap>{view.approval.proposal_hash}</Mono>],
                  ['Note', view.approval.note ?? 'none'],
                  ['Approval', <Mono key="v">{view.approval.approval_id}</Mono>],
                ]} />
              ) : null}
              {view.orders.length > 0 && !outcome ? (
                <p>Orders from this proposal: {view.orders.map((o) => (
                  <span key={o.order_id}><Link to={`/trading?order=${encodeURIComponent(o.order_id)}`}>{o.order_id}</Link> <StatusBadge status={o.status} /> </span>
                ))}</p>
              ) : null}
              <p>
                <Link to={`/audit?object_id=${encodeURIComponent(view.proposal.proposal_id)}`}>Audit trail of this proposal</Link>
                {' · '}
                <Link to={`/audit?correlation_id=${encodeURIComponent(view.proposal.correlation_id)}`}>Audit trail of the whole workflow / correlation</Link>
                {view.workflow_id ? <>{' · '}<Link to={`/audit/evidence/${encodeURIComponent(view.workflow_id)}`}>Evidence package</Link></> : null}
              </p>
            </Panel>
          </div>
        ) : null)}
      </Async>
    </>
  );
}

// ---------------------------------------------------------------- kill switch

export function KillSwitchControl({ state, onChanged }: { state: KillSwitchState; onChanged: () => void }) {
  const { can, session } = useSession();
  const announce = useAnnounce();
  const { reloadHealth } = useSystem();
  const [reason, setReason] = useState('');
  const [touched, setTouched] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const reasonId = useId();
  const errorId = useId();
  const mutation = useMutation<{ active: boolean; reason: string }, { kill_switch: KillSwitchState }>('/controls/kill-switch');
  const allowed = can(PERMISSIONS.killSwitch);
  const target = !state.active;
  const trimmed = reason.trim();
  const valid = trimmed.length >= 3;

  function onSubmit(event: FormEvent) {
    event.preventDefault();
    setTouched(true);
    if (valid) setConfirming(true);
  }

  async function confirm() {
    const result = await mutation.run({ active: target, reason: trimmed });
    setConfirming(false);
    if (result) {
      announce(`Kill switch is now ${result.kill_switch.active ? 'ACTIVE' : 'INACTIVE'}.`);
      setReason('');
      setTouched(false);
      reloadHealth();
      onChanged();
    } else {
      announce('The kill switch change was refused by the server.');
    }
  }

  return (
    <div className="kill" id="kill-switch">
      <DataStamp items={[
        { label: 'Kill switch', value: <span data-testid="kill-state"><StatusBadge status={state.active ? 'ACTIVE' : 'INACTIVE'} tone={state.active ? 'bad' : 'good'} /></span> },
        { label: 'Reason', value: state.reason },
        { label: 'Version', value: String(state.version) },
        { label: 'Changed by', value: <Mono>{state.updated_by}</Mono> },
        { label: 'Changed at', value: formatLondon(state.updated_at) },
      ]} />
      {state.active ? <Notice tone="bad" title="Kill switch ACTIVE:">new proposals are policy-rejected and pre-submission rechecks fail. Working orders are left in the simulator; cancel them explicitly.</Notice> : null}
      {allowed ? (
        <form className="form" onSubmit={onSubmit} noValidate>
          <label htmlFor={reasonId}>Reason (required, recorded in the audit trail)</label>
          <input
            id={reasonId}
            type="text"
            value={reason}
            maxLength={500}
            aria-invalid={touched && !valid}
            aria-describedby={touched && !valid ? errorId : undefined}
            onChange={(e) => setReason(e.target.value)}
            required
          />
          {touched && !valid ? <p id={errorId} className="field-error" role="alert"><span aria-hidden="true">✕ </span>A reason of at least 3 characters is required.</p> : null}
          <div className="btn-row">
            <button type="submit" className={target ? 'btn btn-danger' : 'btn btn-primary'} disabled={mutation.pending}>
              {target ? 'Activate kill switch…' : 'Resume (deactivate kill switch)…'}
            </button>
          </div>
          <ActionError error={mutation.error} />
        </form>
      ) : (
        <Notice tone="info" title="Read-only:">
          only a risk administrator (<code>{PERMISSIONS.killSwitch}</code>) can change the kill switch. Signed in as <code>{session?.role}</code>.
        </Notice>
      )}
      <Dialog
        open={confirming}
        role="alertdialog"
        title={target ? 'Activate the kill switch?' : 'Deactivate the kill switch?'}
        onClose={() => setConfirming(false)}
        description={target
          ? 'All new simulated submissions and pre-submission rechecks will be blocked until a risk administrator resumes.'
          : 'New proposals will again be evaluated normally by the policy gate.'}
        footer={(
          <>
            <button type="button" className="btn" onClick={() => setConfirming(false)} data-autofocus>Cancel</button>
            <button type="button" className={target ? 'btn btn-danger' : 'btn btn-primary'} onClick={() => { void confirm(); }} disabled={mutation.pending}>
              {mutation.pending ? 'Submitting…' : target ? 'Confirm activate' : 'Confirm deactivate'}
            </button>
          </>
        )}
      >
        <Kv rows={[['New state', target ? 'ACTIVE' : 'INACTIVE'], ['Reason', trimmed], ['Acting as', session?.user_id ?? '']]} />
      </Dialog>
    </div>
  );
}

export function ReservationTable({ summary }: { summary: ReservationSummary }) {
  if (summary.buckets.length === 0) return <EmptyState title="No reservation buckets yet.">Buckets appear once a proposal reserves cash or notional headroom.</EmptyState>;
  return (
    <Table
      caption={`Reservation buckets (held reservations: ${summary.held_reservations}, held amount GBP ${summary.held_amount})`}
      dense
      rows={summary.buckets}
      rowKey={(b) => b.bucket}
      columns={[
        { key: 'bucket', header: 'Bucket', rowHeader: true, cell: (b) => <Mono>{b.bucket}</Mono> },
        { key: 'cap', header: 'Cap', numeric: true, cell: (b) => formatMoney(b.cap, 'GBP') },
        { key: 'reserved', header: 'Reserved (held)', numeric: true, cell: (b) => formatMoney(b.reserved, 'GBP') },
        { key: 'used', header: 'Used (consumed)', numeric: true, cell: (b) => formatMoney(b.used, 'GBP') },
        { key: 'policy', header: 'Policy', cell: (b) => <Mono>{b.policy_version}</Mono> },
      ]}
    />
  );
}

// ---------------------------------------------------------------- centre

function proposalColumns() {
  return [
    { key: 'id', header: 'Proposal', rowHeader: true, cell: (p: ProposalListItem) => <Link to={`/compliance/proposals/${encodeURIComponent(p.proposal_id)}`}>{p.proposal_id}</Link> },
    { key: 'status', header: 'Status', cell: (p: ProposalListItem) => <StatusBadge status={p.status} /> },
    { key: 'terms', wrap: true, header: 'Terms', cell: (p: ProposalListItem) => p.legs.map((leg) => `${leg.side} ${formatQuantity(leg.quantity)} ${leg.instrument_id}${leg.limit_price ? ` @ ${formatPrice(leg.limit_price, leg.quote_unit)}` : ''}`).join('; ') },
    { key: 'notional', header: 'Est. notional', numeric: true, cell: (p: ProposalListItem) => formatMoney(p.estimated_notional_base, 'GBP') },
    { key: 'costs', header: 'Est. costs', numeric: true, cell: (p: ProposalListItem) => formatMoney(p.estimated_costs_base, 'GBP') },
    { key: 'proposer', header: 'Proposer', cell: (p: ProposalListItem) => <Mono>{p.proposer_id}</Mono> },
    { key: 'created', header: 'Created', cell: (p: ProposalListItem) => formatLondon(p.created_at) },
    { key: 'expires', header: 'Expires', cell: (p: ProposalListItem) => formatLondon(p.expires_at) },
    { key: 'source', header: 'Origin', cell: (p: ProposalListItem) => (p.workflow_id ? <>copilot <Mono>{p.workflow_id}</Mono></> : 'manual ticket') },
  ];
}

export function ComplianceCentre() {
  const { can } = useSession();
  const location = useLocation();
  const proposals = useApi<Page<ProposalListItem>>('/proposals?limit=200');
  const controls = useApi<ControlsResponse>('/controls');
  const [statusFilter, setStatusFilter] = useState('ALL');

  useEffect(() => {
    if (location.hash && controls.data) document.getElementById(location.hash.slice(1))?.scrollIntoView?.();
  }, [location.hash, controls.data]);

  return (
    <>
      <PageHeader title="Compliance Centre" lede="Approval queue, the kill switch, the active policy and links into the audit trail.">
        <FetchedAt at={proposals.fetchedAt} />
        <button type="button" className="btn" onClick={() => { proposals.reload(); controls.reload(); }}>Refresh</button>
        <Link to="/audit" className="btn">Open audit trail</Link>
      </PageHeader>
      <div className="grid">
        <Panel title="Approval queue" wide note={can(PERMISSIONS.proposalApprove) ? 'Proposals that passed the policy gate and await an independent approver.' : 'Proposals awaiting an independent approver. Your role can review but not decide.'}>
          <Async state={proposals} label="proposals">
            {(page) => {
              const queue = page.items.filter((p) => p.status === 'AWAITING_APPROVAL');
              return queue.length === 0 ? (
                <EmptyState title="Nothing is awaiting approval.">Start a copilot workflow or submit a manual ticket in the Trading Terminal to create a proposal.</EmptyState>
              ) : (
                <Table caption={`Awaiting approval (${queue.length})`} rows={queue} rowKey={(p) => p.proposal_id} columns={proposalColumns()} />
              );
            }}
          </Async>
        </Panel>
        <Panel title="Kill switch" note="Blocks new submissions and every pre-submission recheck. Changing it requires a reason and is audited.">
          <Async state={controls} label="controls">
            {(data) => (
              <>
                <KillSwitchControl state={data.kill_switch} onChanged={controls.reload} />
                <Kv rows={Object.entries(data.kill_switch_semantics).map(([key, value]) => [key.replace(/_/g, ' '), value] as [string, string])} />
              </>
            )}
          </Async>
        </Panel>
        <Panel title="Active policy" note="Illustrative limits; not regulatory thresholds or legal advice.">
          <Async state={controls} label="active policy">
            {(data) => (
              <>
                <DataStamp items={[
                  { label: 'Policy version', value: <Mono>{data.policy_version}</Mono> },
                  { label: 'Status', value: <StatusBadge status="ACTIVE" tone="good" /> },
                  { label: 'Units', value: 'GBP unless a key says otherwise' },
                ]} />
                <p className="muted">{data.note}</p>
                <DataTree value={data.policy} collapseFrom={1} />
                <h3>Policy history</h3>
                <Table
                  caption="Policy history"
                  hideCaption
                  dense
                  rows={data.policy_history}
                  rowKey={(h) => h.policy_version}
                  columns={[
                    { key: 'v', header: 'Version', rowHeader: true, cell: (h) => <Mono>{h.policy_version}</Mono> },
                    { key: 'at', header: 'Activated', cell: (h) => formatLondon(h.activated_at) },
                    { key: 'by', header: 'By', cell: (h) => h.activated_by },
                    { key: 'active', header: 'State', cell: (h) => <StatusBadge status={h.active ? 'ACTIVE' : 'SUPERSEDED'} tone={h.active ? 'good' : 'neutral'} /> },
                  ]}
                />
                <h3>Reservations</h3>
                <ReservationTable summary={data.reservations} />
              </>
            )}
          </Async>
        </Panel>
        <Panel title="All proposals" wide>
          <Async state={proposals} label="proposals" isEmpty={(page) => page.items.length === 0} empty={<EmptyState title="No proposals have been created in this database." />}>
            {(page) => {
              const statuses = Array.from(new Set(page.items.map((p) => p.status))).sort();
              const rows = page.items.filter((p) => statusFilter === 'ALL' || p.status === statusFilter);
              return (
                <>
                  <div className="toolbar">
                    <label className="field-inline">Status
                      <select value={statusFilter} onChange={(e) => setStatusFilter(e.target.value)}>
                        <option value="ALL">All ({page.items.length})</option>
                        {statuses.map((s) => <option key={s} value={s}>{s}</option>)}
                      </select>
                    </label>
                    <span className="muted">{rows.length} of {page.total} proposals</span>
                  </div>
                  <Table caption="All proposals" hideCaption dense rows={rows} rowKey={(p) => p.proposal_id} columns={proposalColumns()} />
                </>
              );
            }}
          </Async>
        </Panel>
      </div>
    </>
  );
}
