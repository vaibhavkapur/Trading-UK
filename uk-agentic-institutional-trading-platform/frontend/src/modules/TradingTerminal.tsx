import { useId, useMemo, useState } from 'react';
import type { FormEvent } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { apiRequest, toApiError } from '../api/client';
import type { ApiError } from '../api/client';
import type { AuditEvent, AuditEventsResponse, ExecutionReport, Fill, MarketSnapshot, OrderDetail, OrderListItem, Page, ProposalView, RoutePlan } from '../api/types';
import { PERMISSIONS, useSession } from '../auth/SessionContext';
import { Dialog } from '../components/Dialog';
import { Table } from '../components/Table';
import { ActionError, Async, BoolBadge, DataStamp, EmptyState, FetchedAt, Kv, Mono, NoteList, Notice, PageHeader, Panel, StatusBadge } from '../components/ui';
import { useAnnounce } from '../lib/Announcer';
import { formatBps, formatLondon, formatLondonTime, formatMoney, formatPrice, formatQuantity } from '../lib/format';
import { useSystem } from '../lib/SystemContext';
import { useApi } from '../lib/useApi';
import { failingFindings } from './Compliance';
import { usePortfolios } from './shared';

const WORKING = new Set(['PENDING_SUBMIT', 'SUBMITTED', 'PARTIALLY_FILLED', 'UNKNOWN']);
const POLL_MS = 5000;
const MAX_POLLS = 120;

// ---------------------------------------------------------------- order detail

export function RoutePlanSummary({ plan }: { plan: RoutePlan }) {
  return (
    <>
      <Kv columns={2} rows={[
        ['Chosen venue', plan.chosen_venue ?? 'none'],
        ['Selection basis', plan.selection_basis],
        ['Time in force', plan.time_in_force],
        ['Eligible venues (envelope)', plan.eligible_venues.join(', ') || 'none'],
        ['Chosen: avg net price', plan.chosen ? formatPrice(plan.chosen.avg_net_price_quote_unit, plan.quote_unit) : '—'],
        ['Chosen: venue fees', plan.chosen ? formatMoney(plan.chosen.fees_base, plan.base_currency, 4) : '—'],
        ['Chosen: est. shortfall', plan.chosen ? formatBps(plan.chosen.implementation_shortfall_bps, 4) : '—'],
        ['Saving vs single primary venue', plan.baseline ? `${formatMoney(plan.baseline.smart_saving_vs_single_primary_base, plan.base_currency, 4)} (primary ${plan.baseline.primary_venue})` : '—'],
      ]} />
      <Table
        caption="Route candidates"
        dense
        rows={plan.candidates}
        rowKey={(c) => c.venue_id}
        columns={[
          { key: 'venue', header: 'Venue', rowHeader: true, cell: (c) => <>{c.venue_id}{c.venue_id === plan.chosen_venue ? <> <StatusBadge status="CHOSEN" tone="good" /></> : null}</> },
          { key: 'elig', header: 'Eligible', cell: (c) => <BoolBadge value={c.eligible} yes="ELIGIBLE" no="NOT ELIGIBLE" noTone="neutral" /> },
          { key: 'reason', wrap: true, header: 'Reason', cell: (c) => (c.reason ? <><Mono>{c.reason}</Mono> <span className="muted">{c.reason_detail}</span></> : <span className="muted">in envelope</span>) },
          { key: 'px', header: `Avg net price (${plan.quote_unit})`, numeric: true, cell: (c) => formatPrice(c.avg_net_price_quote_unit, null) },
          { key: 'fees', header: `Fees (${plan.base_currency})`, numeric: true, cell: (c) => formatMoney(c.fees_base, null, 4) },
          { key: 'is', header: 'Shortfall', numeric: true, cell: (c) => formatBps(c.implementation_shortfall_bps, 4) },
        ]}
      />
    </>
  );
}

function reportTone(type: string): 'good' | 'warn' | 'bad' | 'neutral' {
  if (type === 'FILL') return 'good';
  if (type === 'PARTIAL_FILL' || type === 'NEW') return 'warn';
  if (type === 'REJECTED') return 'bad';
  return 'neutral';
}

export function OrderDetailView({ detail, onChanged, auditEvents }: { detail: OrderDetail; onChanged?: (next: OrderDetail) => void; auditEvents?: AuditEvent[] }) {
  const { can, session } = useSession();
  const announce = useAnnounce();
  const { reloadHealth } = useSystem();
  const [pending, setPending] = useState<'cancel' | 'reconcile' | null>(null);
  const [armed, setArmed] = useState(false);
  const [error, setError] = useState<ApiError | null>(null);
  const order = detail.order;
  const working = WORKING.has(order.status);
  const rejectedEvent = (auditEvents ?? []).find((e) => e.outcome === 'REJECTED' && typeof e.payload.reason === 'string');
  const rejection = rejectedEvent && typeof rejectedEvent.payload.reason === 'string' ? rejectedEvent.payload.reason : null;

  async function act(action: 'cancel' | 'reconcile') {
    setPending(action);
    setError(null);
    try {
      const next = await apiRequest<OrderDetail>(`/orders/${encodeURIComponent(order.order_id)}/${action}`, { method: 'POST', token: session?.token });
      announce(`Order ${order.order_id} ${action} accepted. Status ${next.order.status}.`);
      reloadHealth();
      onChanged?.(next);
    } catch (err) {
      setError(toApiError(err));
      announce(`Order ${action} was refused.`);
    } finally {
      setPending(null);
      setArmed(false);
    }
  }

  return (
    <div className="order-detail">
      <DataStamp items={[
        { label: 'Status', value: <span data-testid="order-status"><StatusBadge status={order.status} /></span> },
        { label: 'Created', value: formatLondon(order.created_at) },
        { label: 'Units', value: `prices in ${order.quote_unit}${order.quote_unit === 'GBX' ? ' (pence)' : ''}; cash in ${order.settlement_currency}` },
        { label: 'Source', value: 'paper OMS (simulated broker)' },
      ]} />
      <Kv columns={2} rows={[
        ['Order', <Mono key="v">{order.order_id}</Mono>],
        ['Client order id', <Mono key="v">{order.client_order_id}</Mono>],
        ['Instrument', <Mono key="v">{order.instrument_id}</Mono>],
        ['Side', <span key="v" className={`side side-${order.side.toLowerCase()}`}>{order.side}</span>],
        ['Ordered quantity', formatQuantity(order.quantity)],
        ['Filled quantity', <span key="v" data-testid="filled-quantity">{formatQuantity(order.filled_quantity)}</span>],
        ['Remaining quantity', <span key="v" data-testid="remaining-quantity">{formatQuantity(detail.remaining_quantity)}</span>],
        ['Order type / limit', `${order.order_type}${order.limit_price ? ` @ ${formatPrice(order.limit_price, order.quote_unit)}` : ''}`],
        ['Broker / venue', `${order.broker_id} / ${order.venue_id}`],
        ['Proposal', <Link key="v" to={`/compliance/proposals/${encodeURIComponent(order.proposal_id)}`}>{order.proposal_id}</Link>],
        ['Correlation', <Link key="v" to={`/audit?correlation_id=${encodeURIComponent(order.correlation_id)}`}>{order.correlation_id}</Link>],
        ['Version', String(order.version)],
      ]} />

      {rejection ? (
        <Notice tone="bad" role="alert" title={`Order ${order.status} at submission:`}>
          <span data-testid="reject-reason">{rejection}</span> <span className="muted">(reason taken from the audit trail; the order record itself carries none)</span>
        </Notice>
      ) : null}

      <h3>Lifecycle (execution reports)</h3>
      {detail.execution_reports.length === 0 ? <EmptyState title="No execution reports yet." /> : (
        <Table<ExecutionReport>
          caption="Execution reports"
          hideCaption
          dense
          rows={detail.execution_reports}
          rowKey={(r) => r.exec_id}
          columns={[
            { key: 'seq', header: 'Seq', numeric: true, cell: (r) => String(r.sequence) },
            { key: 'time', header: 'Time', cell: (r) => formatLondonTime(r.executed_at, { millis: true }) },
            { key: 'type', header: 'Report', rowHeader: true, cell: (r) => <StatusBadge status={r.exec_type} tone={reportTone(r.exec_type)} /> },
            { key: 'lastq', header: 'Last qty', numeric: true, cell: (r) => formatQuantity(r.last_quantity) },
            { key: 'lastp', header: `Last price (${order.quote_unit})`, numeric: true, cell: (r) => formatPrice(r.last_price, null) },
            { key: 'cum', header: 'Cumulative', numeric: true, cell: (r) => formatQuantity(r.cumulative_quantity) },
            { key: 'leaves', header: 'Leaves', numeric: true, cell: (r) => formatQuantity(r.leaves_quantity) },
            { key: 'fee', header: 'Fee', numeric: true, cell: (r) => formatMoney(r.fee_amount, r.fee_currency) },
            { key: 'rej', header: 'Reject reason', cell: (r) => r.reject_reason ?? <span className="muted">none</span> },
          ]}
        />
      )}
      {detail.execution_reports[0] ? <p className="muted">Report source: {detail.execution_reports[0].source}</p> : null}

      <h3>Fills ({detail.fills.length})</h3>
      {detail.fills.length === 0 ? <EmptyState title="No fills yet." /> : (
        <Table<Fill>
          caption="Fills"
          hideCaption
          dense
          rows={detail.fills}
          rowKey={(f) => f.fill_id}
          columns={[
            { key: 'time', header: 'Time', cell: (f) => formatLondonTime(f.executed_at, { millis: true }) },
            { key: 'id', header: 'Fill', rowHeader: true, cell: (f) => <Mono>{f.fill_id}</Mono> },
            { key: 'qty', header: 'Quantity', numeric: true, cell: (f) => formatQuantity(f.quantity) },
            { key: 'px', header: 'Price', numeric: true, cell: (f) => formatPrice(f.price, f.quote_unit) },
            { key: 'gross', header: 'Gross amount', numeric: true, cell: (f) => formatMoney(f.gross_amount, f.settlement_currency) },
            { key: 'fee', header: 'Fee', numeric: true, cell: (f) => formatMoney(f.fee_amount, f.fee_currency) },
            { key: 'venue', header: 'Venue / broker', cell: (f) => `${f.venue_id} / ${f.broker_id}` },
          ]}
        />
      )}

      <h3>Reservations</h3>
      {detail.reservations.length === 0 ? <EmptyState title="No reservations recorded for this order." /> : (
        <Table
          caption="Reservations"
          hideCaption
          dense
          rows={detail.reservations}
          rowKey={(r) => r.bucket}
          columns={[
            { key: 'bucket', header: 'Bucket', rowHeader: true, cell: (r) => <Mono>{r.bucket}</Mono> },
            { key: 'status', header: 'Status', cell: (r) => <StatusBadge status={r.status} /> },
            { key: 'amount', header: 'Reserved', numeric: true, cell: (r) => formatMoney(r.amount, 'GBP') },
            { key: 'consumed', header: 'Consumed', numeric: true, cell: (r) => formatMoney(r.consumed, 'GBP') },
          ]}
        />
      )}

      <h3>Reconciliation</h3>
      <Kv columns={2} rows={[
        ['Reconciled with simulated broker', <BoolBadge key="v" value={detail.reconciliation.reconciled} yes="RECONCILED" no="NOT RECONCILED" noTone="warn" />],
        ['Requires action', <BoolBadge key="v" value={detail.reconciliation.requires_action} yes="ACTION REQUIRED" no="NO ACTION" yesTone="bad" noTone="good" />],
        ['TCA report', detail.tca_report_id ? <Link key="v" to={`/execution?report=${encodeURIComponent(detail.tca_report_id)}`}>{detail.tca_report_id}</Link> : 'not available yet'],
      ]} />

      <h3>Route plan</h3>
      {detail.route_plan ? (
        <>
          <RoutePlanSummary plan={detail.route_plan} />
          <NoteList title="Router limitations" items={detail.route_plan.limitations} />
        </>
      ) : <EmptyState title="No route plan is stored for this order." />}

      {auditEvents && auditEvents.length > 0 ? (
        <>
          <h3>Audit events for this order ({auditEvents.length})</h3>
          <Table<AuditEvent>
            caption="Audit events for this order"
            hideCaption
            dense
            rows={auditEvents}
            rowKey={(e) => e.event_id}
            columns={[
              { key: 'seq', header: 'Seq', numeric: true, cell: (e) => String(e.sequence) },
              { key: 'time', header: 'Time', cell: (e) => formatLondonTime(e.timestamp, { millis: true }) },
              { key: 'action', header: 'Action', rowHeader: true, cell: (e) => <Mono>{e.action}</Mono> },
              { key: 'outcome', header: 'Outcome', cell: (e) => <StatusBadge status={e.outcome} /> },
              { key: 'actor', header: 'Actor', cell: (e) => <Mono>{e.actor}</Mono> },
              { key: 'reason', wrap: true, header: 'Reason', cell: (e) => (typeof e.payload.reason === 'string' ? e.payload.reason : <span className="muted">none</span>) },
            ]}
          />
        </>
      ) : null}

      <h3>Actions</h3>
      <div className="btn-row">
        {can(PERMISSIONS.orderCancel) ? (
          armed ? (
            <>
              <button type="button" className="btn btn-danger" disabled={pending !== null} onClick={() => { void act('cancel'); }}>
                {pending === 'cancel' ? 'Cancelling…' : 'Confirm cancel of remaining quantity'}
              </button>
              <button type="button" className="btn" onClick={() => setArmed(false)}>Keep order</button>
            </>
          ) : (
            <button type="button" className="btn" disabled={!working || pending !== null} onClick={() => setArmed(true)} title={working ? undefined : `A ${order.status} order cannot be cancelled`}>
              Cancel order…
            </button>
          )
        ) : null}
        {can(PERMISSIONS.orderReconcile) ? (
          <button type="button" className="btn" disabled={pending !== null} onClick={() => { void act('reconcile'); }}>
            {pending === 'reconcile' ? 'Reconciling…' : 'Reconcile with simulated broker'}
          </button>
        ) : null}
      </div>
      {!can(PERMISSIONS.orderCancel) && !can(PERMISSIONS.orderReconcile) ? (
        <p className="muted">Your role (<code>{session?.role}</code>) can view orders only. Cancel needs <code>{PERMISSIONS.orderCancel}</code>; reconcile needs <code>{PERMISSIONS.orderReconcile}</code>.</p>
      ) : null}
      {!working && can(PERMISSIONS.orderCancel) ? <p className="muted">Cancel is unavailable: the order is {order.status}.</p> : null}
      <ActionError error={error} />
    </div>
  );
}

function OrderDrawer({ orderId, onClose, onChanged }: { orderId: string; onClose: () => void; onChanged: () => void }) {
  const state = useApi<OrderDetail>(`/orders/${encodeURIComponent(orderId)}`);
  const { can } = useSession();
  const audit = useApi<AuditEventsResponse>(can(PERMISSIONS.auditRead) ? `/audit/events?object_id=${encodeURIComponent(orderId)}&limit=100` : null);
  const [override, setOverride] = useState<OrderDetail | null>(null);
  return (
    <Dialog open variant="drawer" title={`Order ${orderId}`} onClose={onClose}>
      <Async state={state} label="order detail">
        {(detail) => <OrderDetailView detail={override ?? detail} auditEvents={audit.data?.items} onChanged={(next) => { setOverride(next); audit.reload(); onChanged(); }} />}
      </Async>
    </Dialog>
  );
}

// ---------------------------------------------------------------- blotter

export function Blotter({ orders, onOpen }: { orders: OrderListItem[]; onOpen: (orderId: string) => void }) {
  return (
    <Table<OrderListItem>
      caption={`Paper orders (${orders.length})`}
      rows={orders}
      rowKey={(o) => o.order_id}
      columns={[
        { key: 'time', header: 'Created', cell: (o) => formatLondon(o.created_at) },
        { key: 'id', header: 'Order', rowHeader: true, cell: (o) => <button type="button" className="link-button" onClick={() => onOpen(o.order_id)} aria-label={`Open order ${o.order_id}`}>{o.order_id}</button> },
        { key: 'sym', header: 'Symbol', cell: (o) => <><strong>{o.symbol}</strong> <span className="muted">{o.instrument_id}</span></> },
        { key: 'side', header: 'Side', cell: (o) => <span className={`side side-${o.side.toLowerCase()}`}>{o.side}</span> },
        { key: 'qty', header: 'Qty', numeric: true, cell: (o) => formatQuantity(o.quantity) },
        { key: 'filled', header: 'Filled', numeric: true, cell: (o) => formatQuantity(o.filled_quantity) },
        { key: 'rem', header: 'Remaining', numeric: true, cell: (o) => formatQuantity(o.remaining_quantity) },
        { key: 'limit', wrap: true, header: 'Limit', numeric: true, cell: (o) => (o.limit_price ? formatPrice(o.limit_price, o.quote_unit) : o.order_type) },
        { key: 'status', header: 'Status', cell: (o) => <StatusBadge status={o.status} /> },
        { key: 'fills', header: 'Fills', numeric: true, cell: (o) => String(o.fills) },
        { key: 'route', header: 'Broker / venue', cell: (o) => `${o.broker_id} / ${o.venue_id}` },
        { key: 'recon', header: 'Reconciled', cell: (o) => <BoolBadge value={o.reconciled} yes="RECONCILED" no="PENDING" noTone="warn" /> },
      ]}
    />
  );
}

// ---------------------------------------------------------------- ticket

export function TicketResult({ view }: { view: ProposalView }) {
  const failing = failingFindings(view.policy_decisions);
  const rejected = view.status === 'POLICY_REJECTED';
  return (
    <div className="ticket-result" data-testid="ticket-result">
      <Notice tone={rejected ? 'bad' : 'good'} role="status" title={rejected ? 'Proposal created and REJECTED by the policy gate.' : 'Proposal created. No order exists yet.'}>
        {rejected ? 'Nothing can be approved or executed from it.' : 'It now waits for an independent approver.'}
      </Notice>
      <Kv columns={2} rows={[
        ['Proposal', <Link key="v" to={`/compliance/proposals/${encodeURIComponent(view.proposal.proposal_id)}`}>{view.proposal.proposal_id}</Link>],
        ['Status', <span key="v" data-testid="ticket-status"><StatusBadge status={view.status} /></span>],
        ['Estimated notional', formatMoney(view.proposal.estimated_notional_base, 'GBP')],
        ['Estimated explicit costs', formatMoney(view.proposal.estimated_costs_base, 'GBP')],
        ['Proposal hash', <Mono key="v" wrap>{view.proposal_hash}</Mono>],
        ['Replayed (idempotent)', view.replayed ? 'yes — same Idempotency-Key' : 'no'],
      ]} />
      {failing.length > 0 ? (
        <>
          <h3>Failing policy findings ({failing.length})</h3>
          <ul className="finding-list">
            {failing.map((f) => (
              <li key={f.rule_id}>
                <StatusBadge status="FAIL" tone="bad" /> <Mono>{f.reason_code}</Mono> — {f.message}{' '}
                <span className="muted">(observed {f.observed ?? 'n/a'}, limit {f.limit ?? 'n/a'}; rule {f.rule_id})</span>
              </li>
            ))}
          </ul>
        </>
      ) : null}
      <p><Link to={`/compliance/proposals/${encodeURIComponent(view.proposal.proposal_id)}`}>Open the full review in the Compliance Centre</Link></p>
    </div>
  );
}

function newIdempotencyKey(): string {
  return typeof crypto !== 'undefined' && 'randomUUID' in crypto ? crypto.randomUUID() : `ticket-${Date.now()}-${Math.random().toString(16).slice(2)}`;
}

export function OrderTicket({ onCreated }: { onCreated?: () => void }) {
  const { can, session } = useSession();
  const announce = useAnnounce();
  const { reloadHealth, health } = useSystem();
  const portfolios = usePortfolios();
  const snapshot = useApi<MarketSnapshot>('/market/snapshots/current');
  const [portfolioId, setPortfolioId] = useState('');
  const [instrumentId, setInstrumentId] = useState('');
  const [side, setSide] = useState<'BUY' | 'SELL'>('BUY');
  const [quantity, setQuantity] = useState('');
  const [orderType, setOrderType] = useState<'LIMIT' | 'MARKET'>('LIMIT');
  const [limitPrice, setLimitPrice] = useState('');
  const [rationale, setRationale] = useState('');
  const [touched, setTouched] = useState(false);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<ApiError | null>(null);
  const [result, setResult] = useState<ProposalView | null>(null);
  const [idempotencyKey, setIdempotencyKey] = useState(newIdempotencyKey);
  const ids = { pf: useId(), inst: useId(), qty: useId(), limit: useId(), rationale: useId(), type: useId(), qtyErr: useId(), limitErr: useId(), instErr: useId() };

  const allowed = can(PERMISSIONS.proposalCreate);
  const portfolioOptions = portfolios.data?.items ?? [];
  const effectivePortfolio = portfolioId || portfolioOptions[0]?.portfolio_id || '';
  const quotes = useMemo(() => snapshot.data?.quotes ?? [], [snapshot.data]);
  const quote = quotes.find((q) => q.instrument_id === instrumentId);
  const decimal = /^[0-9]+(\.[0-9]+)?$/;
  const qtyValid = decimal.test(quantity.trim()) && Number(quantity) > 0;
  const limitValid = limitPrice.trim() === '' || decimal.test(limitPrice.trim());
  const instValid = instrumentId !== '';
  const valid = qtyValid && limitValid && instValid && effectivePortfolio !== '';

  async function submit(event: FormEvent) {
    event.preventDefault();
    setTouched(true);
    if (!valid || !allowed) return;
    setPending(true);
    setError(null);
    setResult(null);
    const trade: Record<string, string> = { instrument_id: instrumentId, side, quantity: quantity.trim(), order_type: orderType };
    if (orderType === 'LIMIT' && limitPrice.trim()) trade.limit_price = limitPrice.trim();
    try {
      const view = await apiRequest<ProposalView>(`/portfolios/${encodeURIComponent(effectivePortfolio)}/rebalance-proposals`, {
        method: 'POST',
        token: session?.token,
        headers: { 'Idempotency-Key': idempotencyKey },
        body: { trades: [trade], rationale: rationale.trim() },
      });
      setResult(view);
      setIdempotencyKey(newIdempotencyKey());
      announce(`Proposal ${view.proposal.proposal_id} created with status ${view.status}.`);
      reloadHealth();
      onCreated?.();
    } catch (err) {
      setError(toApiError(err));
      announce('The proposal request failed.');
    } finally {
      setPending(false);
    }
  }

  return (
    <Panel title="Manual order ticket → proposal" note="This ticket does NOT place an order. It creates a typed PROPOSAL, runs it through the policy gate, and leaves it for an independent approver.">
      {health?.kill_switch.active ? <Notice tone="bad" title="Kill switch ACTIVE:">a proposal created now will be policy-rejected (KILL_SWITCH_ACTIVE).</Notice> : null}
      {!allowed ? (
        <Notice tone="warn" title="Ticket disabled:">your role (<code>{session?.role}</code>) does not hold <code>{PERMISSIONS.proposalCreate}</code>.</Notice>
      ) : null}
      <form className="form form-grid" onSubmit={(e) => { void submit(e); }} noValidate aria-label="Manual order ticket">
        <fieldset disabled={!allowed || pending}>
          <legend className="sr-only">Proposal terms</legend>
          <div className="field">
            <label htmlFor={ids.pf}>Portfolio</label>
            <select id={ids.pf} value={effectivePortfolio} onChange={(e) => setPortfolioId(e.target.value)}>
              {portfolioOptions.length === 0 ? <option value="">No portfolio available</option> : null}
              {portfolioOptions.map((p) => <option key={p.portfolio_id} value={p.portfolio_id}>{p.portfolio_id} ({p.account_id}, base {p.base_currency})</option>)}
            </select>
          </div>
          <div className="field">
            <label htmlFor={ids.inst}>Instrument</label>
            <select id={ids.inst} value={instrumentId} onChange={(e) => setInstrumentId(e.target.value)} aria-invalid={touched && !instValid} aria-describedby={touched && !instValid ? ids.instErr : undefined} required>
              <option value="">Select an instrument…</option>
              {quotes.map((q) => <option key={q.instrument_id} value={q.instrument_id}>{q.symbol} — {q.instrument_id} ({q.asset_class}, {q.quote_unit}{q.executable ? '' : ', indicative'})</option>)}
            </select>
            {touched && !instValid ? <p id={ids.instErr} className="field-error" role="alert">Choose an instrument.</p> : null}
          </div>
          <fieldset className="field radio-group">
            <legend>Side</legend>
            <label><input type="radio" name="side" value="BUY" checked={side === 'BUY'} onChange={() => setSide('BUY')} /> BUY</label>
            <label><input type="radio" name="side" value="SELL" checked={side === 'SELL'} onChange={() => setSide('SELL')} /> SELL</label>
          </fieldset>
          <div className="field">
            <label htmlFor={ids.qty}>Quantity (shares)</label>
            <input id={ids.qty} inputMode="decimal" value={quantity} onChange={(e) => setQuantity(e.target.value)} aria-invalid={touched && !qtyValid} aria-describedby={touched && !qtyValid ? ids.qtyErr : undefined} required />
            {touched && !qtyValid ? <p id={ids.qtyErr} className="field-error" role="alert">Enter a positive number, digits only (for example 100).</p> : null}
          </div>
          <div className="field">
            <label htmlFor={ids.type}>Order type</label>
            <select id={ids.type} value={orderType} onChange={(e) => setOrderType(e.target.value as 'LIMIT' | 'MARKET')}>
              <option value="LIMIT">LIMIT</option>
              <option value="MARKET">MARKET (the demo policy allows LIMIT only)</option>
            </select>
          </div>
          <div className="field">
            <label htmlFor={ids.limit}>Limit price in {quote?.quote_unit ?? 'the quote unit'}{quote?.quote_unit === 'GBX' ? ' (pence)' : ''} — optional</label>
            <input id={ids.limit} inputMode="decimal" value={limitPrice} disabled={orderType !== 'LIMIT'} onChange={(e) => setLimitPrice(e.target.value)} aria-invalid={touched && !limitValid} aria-describedby={touched && !limitValid ? ids.limitErr : undefined} placeholder="blank = server default" />
            {touched && !limitValid ? <p id={ids.limitErr} className="field-error" role="alert">Digits and one decimal point only.</p> : null}
            {quote ? <p className="field-hint">Touch: bid {formatPrice(quote.bid, quote.quote_unit)} / ask {formatPrice(quote.ask, quote.quote_unit)}; settles in {quote.settlement_currency}. Blank lets the server set a limit a few ticks through the touch.</p> : null}
          </div>
          <div className="field field-wide">
            <label htmlFor={ids.rationale}>Rationale (optional)</label>
            <input id={ids.rationale} value={rationale} maxLength={2000} onChange={(e) => setRationale(e.target.value)} />
          </div>
          <div className="btn-row field-wide">
            <button type="submit" className="btn btn-primary">{pending ? 'Creating proposal…' : 'Create proposal for approval'}</button>
            <span className="muted">Creates a proposal, not an order.</span>
          </div>
        </fieldset>
      </form>
      <ActionError error={error} />
      {result ? <TicketResult view={result} /> : null}
    </Panel>
  );
}

// ---------------------------------------------------------------- module

export function TradingTerminal() {
  const [params, setParams] = useSearchParams();
  const [paused, setPaused] = useState(false);
  const orders = useApi<Page<OrderListItem>>('/orders?limit=200', { pollMs: POLL_MS, maxPolls: MAX_POLLS, paused });
  const openId = params.get('order');
  const exhausted = orders.pollsLeft === 0;

  function open(orderId: string | null) {
    const next = new URLSearchParams(params);
    if (orderId) next.set('order', orderId);
    else next.delete('order');
    setParams(next, { replace: true });
  }

  return (
    <>
      <PageHeader title="Trading Terminal" lede="Paper order blotter and a manual ticket that creates proposals for approval. Orders exist only inside the simulator.">
        <FetchedAt at={orders.fetchedAt} />
      </PageHeader>
      <div className="grid">
        <Panel
          title="Paper order blotter"
          wide
          actions={(
            <>
              <span className="muted" role="status">
                {paused ? 'Auto-refresh paused' : exhausted ? 'Auto-refresh stopped (limit reached)' : `Auto-refresh every ${POLL_MS / 1000} s (${orders.pollsLeft} polls left)`}
              </span>
              <button type="button" className="btn" aria-pressed={paused} onClick={() => setPaused((v) => !v)}>
                {paused ? 'Resume auto-refresh' : 'Pause auto-refresh'}
              </button>
              {exhausted && !paused ? <button type="button" className="btn" onClick={() => { setPaused(true); window.setTimeout(() => setPaused(false), 0); }}>Restart polling</button> : null}
              <button type="button" className="btn" onClick={orders.reload} disabled={orders.refreshing}>Refresh now</button>
            </>
          )}
        >
          <DataStamp items={[
            { label: 'Source', value: 'GET /v1/orders (paper OMS, simulated brokers)' },
            { label: 'Units', value: 'limit in the quote unit (GBX = pence); quantities in shares' },
            { label: 'Scope', value: 'accounts of the signed-in identity' },
          ]} />
          <Async state={orders} label="orders" isEmpty={(page) => page.items.length === 0} empty={(
            <EmptyState title="No paper orders yet.">
              Orders appear here only after an independent approver approves a proposal. Start in the <Link to="/copilot">AI Copilot</Link> or use the ticket below, then approve in the <Link to="/compliance">Compliance Centre</Link>.
            </EmptyState>
          )}>
            {(page) => <Blotter orders={page.items} onOpen={open} />}
          </Async>
        </Panel>
        <OrderTicket onCreated={orders.reload} />
      </div>
      {openId ? <OrderDrawer key={openId} orderId={openId} onClose={() => open(null)} onChanged={orders.reload} /> : null}
    </>
  );
}
