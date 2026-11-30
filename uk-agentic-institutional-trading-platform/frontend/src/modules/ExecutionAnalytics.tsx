import { useId, useState } from 'react';
import type { FormEvent } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { query } from '../api/client';
import type { Instrument, Json, RouteComparison, TcaReport } from '../api/types';
import { DataTree } from '../components/DataTree';
import { Table } from '../components/Table';
import { Async, BoolBadge, DataStamp, EmptyState, Metric, MetricRow, Mono, NoteList, Notice, PageHeader, Panel, StatusBadge, SyntheticTag } from '../components/ui';
import { formatBps, formatFixed, formatLondon, formatMoney, formatPrice, formatQuantity } from '../lib/format';
import { useApi } from '../lib/useApi';
import { arr, num, obj, str, strings } from './shared';

function hundredthsBps(value: number | undefined): string {
  return value === undefined ? '—' : `${formatFixed(String(value / 100), 2)} bps`;
}

export function RouteComparisonView({ data }: { data: RouteComparison }) {
  const plan = data.plan;
  const strategies = Object.entries(plan.baseline?.strategies ?? {});
  return (
    <>
      <DataStamp items={[
        { label: 'Book time', value: formatLondon(str(plan.inputs.book_timestamp)) },
        { label: 'Order', value: `${data.side} ${formatQuantity(data.quantity)} ${data.instrument_id}` },
        { label: 'Limit', value: formatPrice(data.limit_price, data.quote_unit) },
        { label: 'Notional', value: formatMoney(data.notional_gbp, 'GBP') },
        { label: 'Units', value: `prices in ${plan.quote_unit}${plan.quote_unit === 'GBX' ? ' (pence)' : ''}; fees and notional in ${plan.base_currency}` },
        { label: 'Source', value: <>smart-router engine (estimate; nothing is sent) <SyntheticTag /></> },
      ]} />
      <MetricRow>
        <Metric label="Chosen venue" value={<span data-testid="chosen-venue">{plan.chosen_venue ?? 'none'}</span>} sub={plan.selection_basis} />
        <Metric label="Chosen avg net price" value={formatPrice(plan.chosen?.avg_net_price_quote_unit, plan.quote_unit)} />
        <Metric label="Chosen venue fees" value={formatMoney(plan.chosen?.fees_base, plan.base_currency, 4)} />
        <Metric label="Saving vs single primary venue" value={<span data-testid="baseline-saving">{formatMoney(plan.baseline?.smart_saving_vs_single_primary_base, plan.base_currency, 4)}</span>} sub={`primary venue ${plan.baseline?.primary_venue ?? 'n/a'}`} />
        <Metric label="Split recommended" value={<BoolBadge value={plan.split_recommended} yes="SPLIT" no="SINGLE VENUE" yesTone="info" noTone="neutral" />} />
      </MetricRow>
      <p className="muted">Eligible brokers: {data.eligible_brokers.join(', ') || 'none'} · eligible venues: {plan.eligible_venues.join(', ') || 'none'} · time in force {plan.time_in_force}.</p>
      <Table
        caption={`Venue candidates (${plan.candidates.length})`}
        rows={plan.candidates}
        rowKey={(c) => c.venue_id}
        rowClassName={(c) => (c.venue_id === plan.chosen_venue ? 'row-good' : undefined)}
        columns={[
          { key: 'venue', header: 'Venue', rowHeader: true, cell: (c) => <>{c.venue_id}{c.venue_id === plan.chosen_venue ? <> <StatusBadge status="CHOSEN" tone="good" /></> : null}</> },
          { key: 'elig', header: 'Eligibility', cell: (c) => <BoolBadge value={c.eligible} yes="ELIGIBLE" no="NOT ELIGIBLE" noTone="neutral" /> },
          { key: 'reason', wrap: true, header: 'Reason', cell: (c) => (c.reason ? <><Mono>{c.reason}</Mono> <span className="muted">{c.reason_detail}</span></> : <span className="muted">inside the approved envelope</span>) },
          { key: 'state', header: 'Simulated outcome', cell: (c) => (c.router_state ? <StatusBadge status={c.router_state} /> : <span className="muted">not costed</span>) },
          { key: 'px', header: `Avg net price (${plan.quote_unit})`, numeric: true, cell: (c) => formatPrice(c.avg_net_price_quote_unit, null) },
          { key: 'fees', header: `Fees (${plan.base_currency})`, numeric: true, cell: (c) => formatFixed(c.fees_base, 4) },
          { key: 'net', header: `Net notional (${plan.base_currency})`, numeric: true, cell: (c) => formatFixed(c.net_notional_base, 2) },
          { key: 'is', header: 'Shortfall', numeric: true, cell: (c) => formatBps(c.implementation_shortfall_bps, 4) },
          { key: 'taker', header: 'Taker fee', numeric: true, cell: (c) => hundredthsBps(c.fee_schedule?.taker_hundredths_bps) },
          { key: 'ticket', header: 'Ticket fee', numeric: true, cell: (c) => (c.fee_schedule ? formatMoney(c.fee_schedule.fixed_ticket_fee, c.fee_schedule.fee_ccy) : '—') },
          { key: 'lat', header: 'Latency (µs)', numeric: true, cell: (c) => (c.one_way_latency_us === undefined ? '—' : String(c.one_way_latency_us)) },
        ]}
      />
      {strategies.length > 0 ? (
        <Table
          caption="Routing strategy baseline"
          rows={strategies}
          rowKey={([name]) => name}
          columns={[
            { key: 'name', header: 'Strategy', rowHeader: true, cell: ([name]) => name.replace(/_/g, ' ') },
            { key: 'px', header: `Avg net price (${plan.quote_unit})`, numeric: true, cell: ([, s]) => formatPrice(s.avg_net_price_quote_unit, null) },
            { key: 'fees', header: `Fees (${plan.base_currency})`, numeric: true, cell: ([, s]) => formatFixed(s.fees_base, 4) },
            { key: 'net', header: `Net notional (${plan.base_currency})`, numeric: true, cell: ([, s]) => formatFixed(s.net_notional_base, 2) },
            { key: 'is', header: 'Shortfall', numeric: true, cell: ([, s]) => formatBps(s.implementation_shortfall_bps, 4) },
            { key: 'filled', header: 'Fully filled', cell: ([, s]) => <BoolBadge value={s.fully_filled ?? null} yes="FILLED" no="PARTIAL" noTone="warn" /> },
          ]}
        />
      ) : null}
      <NoteList title="Router limitations" items={plan.limitations} />
    </>
  );
}

function RouteForm() {
  const instruments = useApi<{ items: Instrument[] }>('/market/instruments');
  const [instrumentId, setInstrumentId] = useState('EQ.AZN.XLON');
  const [side, setSide] = useState('BUY');
  const [quantity, setQuantity] = useState('1000');
  const [submitted, setSubmitted] = useState<{ instrument_id: string; side: string; quantity: string } | null>(null);
  const [touched, setTouched] = useState(false);
  const ids = { inst: useId(), side: useId(), qty: useId(), err: useId() };
  const valid = /^[0-9]+$/.test(quantity) && Number(quantity) > 0;
  const comparison = useApi<RouteComparison>(submitted ? `/execution/route-comparison${query(submitted)}` : null);
  const options = (instruments.data?.items ?? []).filter((i) => i.asset_class === 'EQUITY' || i.asset_class === 'ETF');

  function submit(event: FormEvent) {
    event.preventDefault();
    setTouched(true);
    if (!valid) return;
    setSubmitted({ instrument_id: instrumentId, side, quantity });
  }

  return (
    <Panel title="Route comparison" wide note="Simulated venue comparison for a hypothetical order. It is an estimate from the router engine on synthetic books; no order is created or sent.">
      <form className="form form-inline" onSubmit={submit} noValidate aria-label="Route comparison">
        <div className="field">
          <label htmlFor={ids.inst}>Instrument</label>
          <select id={ids.inst} value={instrumentId} onChange={(e) => setInstrumentId(e.target.value)}>
            {options.length === 0 ? <option value={instrumentId}>{instrumentId}</option> : null}
            {options.map((i) => <option key={i.instrument_id} value={i.instrument_id}>{i.symbol} — {i.instrument_id} ({i.quote_unit})</option>)}
          </select>
        </div>
        <div className="field">
          <label htmlFor={ids.side}>Side</label>
          <select id={ids.side} value={side} onChange={(e) => setSide(e.target.value)}>
            <option value="BUY">BUY</option>
            <option value="SELL">SELL</option>
          </select>
        </div>
        <div className="field">
          <label htmlFor={ids.qty}>Quantity (whole shares)</label>
          <input id={ids.qty} inputMode="numeric" value={quantity} onChange={(e) => setQuantity(e.target.value)} aria-invalid={touched && !valid} aria-describedby={touched && !valid ? ids.err : undefined} />
          {touched && !valid ? <p id={ids.err} className="field-error" role="alert">Enter a whole number greater than zero.</p> : null}
        </div>
        <div className="btn-row">
          <button type="submit" className="btn btn-primary">Compare routes</button>
        </div>
      </form>
      {submitted === null ? <EmptyState title="No comparison yet.">Choose an instrument, side and quantity, then compare routes.</EmptyState> : (
        <Async state={comparison} label="route comparison">{(data) => <RouteComparisonView data={data} />}</Async>
      )}
    </Panel>
  );
}

export function TcaReportView({ report }: { report: TcaReport }) {
  const attribution = report.attribution;
  const units = obj(attribution.units);
  const settle = str(units.settlement_currency) ?? report.fee_currency;
  const baseCcy = str(units.base_currency) ?? 'GBP';
  const children = arr(attribution.child_fills).map(obj);
  const reasonCodes = strings(attribution.reason_codes);
  return (
    <div className="tca" data-testid="tca-report">
      <DataStamp items={[
        { label: 'Report', value: <Mono>{report.report_id}</Mono> },
        { label: 'Order', value: <Link to={`/trading?order=${encodeURIComponent(report.parent_order_id)}`}>{report.parent_order_id}</Link> },
        { label: 'Arrival time', value: formatLondon(report.arrival_time) },
        { label: 'Units', value: `prices in ${report.quote_unit}${report.quote_unit === 'GBX' ? ' (pence)' : ''}; costs in ${baseCcy}` },
        { label: 'Engine status', value: <StatusBadge status={str(attribution.status)} /> },
        { label: 'Source', value: <>TCA engine <SyntheticTag /></> },
      ]} />
      <Notice tone="info" title="Sign convention:">{report.sign_convention}</Notice>
      <MetricRow>
        <Metric label="Arrival price (mid)" value={<span data-testid="tca-arrival">{formatPrice(report.arrival_price, report.quote_unit)}</span>} />
        <Metric label="Average fill price" value={<span data-testid="tca-avg-fill">{formatPrice(report.average_fill_price, report.quote_unit)}</span>} />
        <Metric label="Implementation shortfall" value={<span data-testid="tca-shortfall">{formatBps(report.implementation_shortfall_bps, 4)}</span>} sub={`${formatMoney(report.shortfall_amount, settle)} vs arrival`} />
        <Metric label="Fees" value={formatMoney(report.fee_amount, report.fee_currency)} sub={`${formatBps(num(attribution.explicit_fees_bps), 4)} of paper notional`} />
        <Metric label="Total cost" value={<span data-testid="tca-total-cost">{formatMoney(report.total_cost_base, baseCcy)}</span>} sub={`${formatBps(num(attribution.total_is_bps), 4)} all-in`} />
        <Metric label="Filled / ordered" value={`${formatQuantity(report.filled_quantity)} / ${formatQuantity(report.ordered_quantity)}`} sub={`${report.side}; fill rate ${formatFixed(num(attribution.fill_rate_pct), 2)}%`} />
      </MetricRow>
      {reasonCodes.length > 0 ? (
        <Notice tone="warn" title="Missing inputs / degraded benchmarks:">
          {reasonCodes.map((code) => <Mono key={code}>{code} </Mono>)}
        </Notice>
      ) : null}
      {children.length > 0 ? (
        <Table<Record<string, Json>>
          caption="Child fills"
          dense
          rows={children}
          rowKey={(c) => String(c.fill_id)}
          columns={[
            { key: 'id', header: 'Fill', rowHeader: true, cell: (c) => <Mono>{str(c.fill_id)}</Mono> },
            { key: 'venue', header: 'Venue', cell: (c) => str(c.venue) },
            { key: 'qty', header: 'Quantity', numeric: true, cell: (c) => formatQuantity(num(c.quantity)) },
            { key: 'px', header: 'Price', numeric: true, cell: (c) => formatPrice(num(c.price), report.quote_unit) },
            { key: 'slip', header: 'Arrival slippage', numeric: true, cell: (c) => formatBps(num(c.arrival_slippage_bps), 4) },
            { key: 'fee', header: 'Explicit fee', numeric: true, cell: (c) => formatMoney(num(c.explicit_fee_settlement), settle) },
          ]}
        />
      ) : null}
      <NoteList title="Limitations" items={report.limitations} />
      <details className="tree-details">
        <summary>Full attribution</summary>
        <DataTree value={attribution} omit={['child_fills']} collapseFrom={1} />
      </details>
    </div>
  );
}

function TcaPanel() {
  const [params, setParams] = useSearchParams();
  const list = useApi<{ items: TcaReport[] }>('/tca/reports');
  const requested = params.get('report');
  const reports = list.data?.items ?? [];
  const selected = reports.find((r) => r.report_id === requested) ?? reports[reports.length - 1];
  const direct = useApi<TcaReport>(requested && list.data && !reports.some((r) => r.report_id === requested) ? `/tca/reports/${encodeURIComponent(requested)}` : null);

  function select(id: string) {
    const next = new URLSearchParams(params);
    next.set('report', id);
    setParams(next, { replace: true });
  }

  return (
    <Panel title="Transaction cost analysis" wide note="One report per filled paper order, measured against the arrival mid.">
      <Async state={list} label="TCA reports" isEmpty={(d) => d.items.length === 0 && !requested} empty={<EmptyState title="No TCA reports yet.">A report is produced after a paper order fills. Approve a proposal in the <Link to="/compliance">Compliance Centre</Link> first.</EmptyState>}>
        {(data) => (
          <>
            {data.items.length > 0 ? (
              <Table
                caption={`TCA reports (${data.items.length})`}
                dense
                rows={data.items}
                rowKey={(r) => r.report_id}
                columns={[
                  { key: 'id', header: 'Report', rowHeader: true, cell: (r) => <button type="button" className="link-button" aria-current={r.report_id === selected?.report_id ? 'true' : undefined} onClick={() => select(r.report_id)}>{r.report_id}</button> },
                  { key: 'side', header: 'Side', cell: (r) => r.side },
                  { key: 'qty', header: 'Filled / ordered', numeric: true, cell: (r) => `${formatQuantity(r.filled_quantity)} / ${formatQuantity(r.ordered_quantity)}` },
                  { key: 'arr', header: 'Arrival', numeric: true, cell: (r) => formatPrice(r.arrival_price, r.quote_unit) },
                  { key: 'avg', header: 'Avg fill', numeric: true, cell: (r) => formatPrice(r.average_fill_price, r.quote_unit) },
                  { key: 'is', header: 'Shortfall', numeric: true, cell: (r) => formatBps(r.implementation_shortfall_bps, 4) },
                  { key: 'fee', header: 'Fees', numeric: true, cell: (r) => formatMoney(r.fee_amount, r.fee_currency) },
                  { key: 'tot', header: 'Total cost (GBP)', numeric: true, cell: (r) => formatMoney(r.total_cost_base, 'GBP') },
                ]}
              />
            ) : null}
            {direct.data ? <TcaReportView report={direct.data} /> : null}
            {direct.error ? <Notice tone="bad" role="alert" title="Requested report not available:"><Mono>{direct.error.code}</Mono> {direct.error.message}</Notice> : null}
            {!direct.data && selected ? <TcaReportView report={selected} /> : null}
          </>
        )}
      </Async>
    </Panel>
  );
}

export function ExecutionAnalytics() {
  return (
    <>
      <PageHeader title="Execution Analytics" lede="Simulated route comparison across venues, and transaction cost analysis of filled paper orders." />
      <div className="grid">
        <RouteForm />
        <TcaPanel />
      </div>
    </>
  );
}
