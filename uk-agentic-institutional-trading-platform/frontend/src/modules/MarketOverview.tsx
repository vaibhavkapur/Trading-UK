import { useEffect, useMemo, useState } from 'react';
import type { Instrument, Json, MarketSnapshot, Quote } from '../api/types';
import { query } from '../api/client';
import { DataTree } from '../components/DataTree';
import type { Column } from '../components/Table';
import { Table } from '../components/Table';
import { Async, DataStamp, EmptyState, FetchedAt, Kv, Mono, NoteList, Notice, PageHeader, Panel, StatusBadge, SyntheticTag } from '../components/ui';
import { formatInteger, formatLondon, formatMoney, formatNumber, formatPercentFraction, formatPrice, formatSeconds, shortHash } from '../lib/format';
import { useApi } from '../lib/useApi';
import { RunGuard, RunStamp, arr, num, obj, str, strings, useDesk } from './shared';

const quoteColumns = (maxAge: number): Array<Column<Quote>> => [
  { key: 'symbol', header: 'Symbol', rowHeader: true, cell: (q) => <><strong>{q.symbol}</strong> <span className="muted">{q.instrument_id}</span></> },
  { key: 'name', header: 'Name', cell: (q) => q.name },
  { key: 'class', header: 'Class', cell: (q) => q.asset_class },
  { key: 'bid', header: 'Bid', numeric: true, cell: (q) => formatPrice(q.bid, null) },
  { key: 'ask', header: 'Ask', numeric: true, cell: (q) => formatPrice(q.ask, null) },
  { key: 'last', header: 'Last', numeric: true, cell: (q) => formatPrice(q.last, null) },
  { key: 'mid', header: 'Mid', numeric: true, cell: (q) => formatPrice(q.mid, null) },
  { key: 'unit', header: 'Quote unit → settles', cell: (q) => <><strong>{q.quote_unit}</strong>{q.quote_unit === 'GBX' ? ' (pence)' : ''} → {q.settlement_currency}</> },
  { key: 'age', header: `Age (max ${maxAge} s)`, numeric: true, cell: (q) => formatSeconds(q.age_seconds) },
  { key: 'fresh', header: 'Freshness', cell: (q) => <StatusBadge status={q.fresh ? 'FRESH' : 'STALE'} tone={q.fresh ? 'good' : 'bad'} /> },
  { key: 'exec', header: 'Executable?', cell: (q) => <StatusBadge status={q.executable ? 'EXECUTABLE' : 'INDICATIVE'} tone={q.executable ? 'good' : 'warn'} /> },
  { key: 'quality', header: 'Quality', cell: (q) => <StatusBadge status={q.quality} /> },
  { key: 'asof', header: 'Quote time', cell: (q) => formatLondon(q.as_of) },
];

function QuotesPanel({ snapshot }: { snapshot: MarketSnapshot }) {
  const [filter, setFilter] = useState('');
  const [assetClass, setAssetClass] = useState('ALL');
  const classes = useMemo(() => Array.from(new Set(snapshot.quotes.map((q) => q.asset_class))).sort(), [snapshot.quotes]);
  const rows = snapshot.quotes.filter((q) => {
    if (assetClass !== 'ALL' && q.asset_class !== assetClass) return false;
    const needle = filter.trim().toLowerCase();
    return !needle || `${q.symbol} ${q.name} ${q.instrument_id}`.toLowerCase().includes(needle);
  });
  const stale = snapshot.quotes.filter((q) => !q.fresh).length;
  const indicative = snapshot.quotes.filter((q) => !q.executable).length;
  return (
    <Panel title="Snapshot quotes" wide note="Prices are shown in each instrument's quote unit. GBX is pence: LSE lines are quoted in GBX and settle in GBP.">
      <DataStamp items={[
        { label: 'Snapshot', value: <Mono>{snapshot.snapshot_id}</Mono> },
        { label: 'Data as of', value: snapshot.as_of_london },
        { label: 'Scenario clock', value: snapshot.scenario_clock_london },
        { label: 'Max quote age', value: `${snapshot.max_quote_age_seconds} s (policy)` },
        { label: 'Source', value: <><Mono>{snapshot.provenance.source_id}</Mono> <SyntheticTag /></> },
        { label: 'Status', value: <>{snapshot.quotes.length} quotes · {stale} stale · {indicative} indicative</> },
      ]} />
      <p className="muted">{snapshot.provenance.note} Snapshot hash <span title={snapshot.snapshot_hash}><Mono>{shortHash(snapshot.snapshot_hash)}</Mono></span>.</p>
      <div className="toolbar">
        <label className="field-inline">Filter quotes
          <input type="search" value={filter} onChange={(e) => setFilter(e.target.value)} placeholder="symbol or name" />
        </label>
        <label className="field-inline">Asset class
          <select value={assetClass} onChange={(e) => setAssetClass(e.target.value)}>
            <option value="ALL">All</option>
            {classes.map((c) => <option key={c} value={c}>{c}</option>)}
          </select>
        </label>
        <span className="muted" role="status">{rows.length} of {snapshot.quotes.length} shown</span>
      </div>
      {rows.length === 0 ? <EmptyState title="No quotes match the filter." /> : (
        <Table caption="Snapshot quotes" hideCaption columns={quoteColumns(snapshot.max_quote_age_seconds)} rows={rows} rowKey={(q) => q.instrument_id} rowClassName={(q) => (q.fresh ? undefined : 'row-bad')} dense />
      )}
    </Panel>
  );
}

function FxPanel({ snapshot }: { snapshot: MarketSnapshot }) {
  return (
    <Panel title="FX rates" note="Direction is explicit: the rate is units of the quote currency per one unit of the base currency.">
      {snapshot.fx_rates.length === 0 ? <EmptyState title="No FX rates in this snapshot." /> : (
        <Table
          caption="FX rates"
          hideCaption
          rows={snapshot.fx_rates}
          rowKey={(r) => `${r.base}${r.quote}`}
          columns={[
            { key: 'pair', header: 'Pair', rowHeader: true, cell: (r) => `${r.base}/${r.quote}` },
            { key: 'dir', header: 'Direction', cell: (r) => `1 ${r.base} = ${formatPrice(r.mid, r.quote, 4)}` },
            { key: 'bid', header: 'Bid', numeric: true, cell: (r) => formatPrice(r.bid, null, 4) },
            { key: 'ask', header: 'Ask', numeric: true, cell: (r) => formatPrice(r.ask, null, 4) },
            { key: 'mid', header: 'Mid', numeric: true, cell: (r) => formatPrice(r.mid, null, 4) },
            { key: 'ts', header: 'Rate time', cell: (r) => formatLondon(r.timestamp) },
            { key: 'src', header: 'Source', cell: (r) => <Mono>{r.source_id}</Mono> },
          ]}
        />
      )}
    </Panel>
  );
}

function InstrumentSearch() {
  const [text, setText] = useState('');
  const [q, setQ] = useState('');
  useEffect(() => {
    const id = window.setTimeout(() => setQ(text.trim()), 250);
    return () => window.clearTimeout(id);
  }, [text]);
  const state = useApi<{ items: Instrument[] }>(`/market/instruments${query({ q })}`);
  return (
    <Panel title="Instrument search" note="Instrument master (synthetic). Search by symbol, name or identifier.">
      <div className="toolbar">
        <label className="field-inline">Search instruments
          <input type="search" value={text} maxLength={40} onChange={(e) => setText(e.target.value)} placeholder="e.g. AZN, gilt, FTSE" />
        </label>
      </div>
      <Async state={state} label="instruments" isEmpty={(d) => d.items.length === 0} empty={<EmptyState title={`No instrument matches “${q}”.`}>Try a symbol such as AZN or a class such as GILT.</EmptyState>}>
        {(data) => (
          <Table
            caption={`Instruments (${data.items.length})`}
            dense
            rows={data.items}
            rowKey={(i) => i.instrument_id}
            columns={[
              { key: 'id', header: 'Instrument', rowHeader: true, cell: (i) => <Mono>{i.instrument_id}</Mono> },
              { key: 'sym', header: 'Symbol', cell: (i) => i.symbol },
              { key: 'name', header: 'Name', cell: (i) => i.name },
              { key: 'class', header: 'Class', cell: (i) => i.asset_class },
              { key: 'unit', header: 'Quote unit', cell: (i) => i.quote_unit },
              { key: 'ccy', header: 'Settles in', cell: (i) => i.settlement_currency },
              { key: 'tick', header: 'Tick', numeric: true, cell: (i) => formatPrice(i.tick_size, i.quote_unit, 0) },
              { key: 'lot', header: 'Lot', numeric: true, cell: (i) => formatPrice(i.lot_size, null, 0) },
              { key: 'mult', header: 'Multiplier', numeric: true, cell: (i) => formatPrice(i.multiplier, null, 0) },
              { key: 'exp', header: 'Expiry', cell: (i) => (i.expiry ? formatLondon(i.expiry) : 'none') },
              { key: 'cal', header: 'Calendar', cell: (i) => i.calendar },
            ]}
          />
        )}
      </Async>
    </Panel>
  );
}

function ScannerPanel() {
  const state = useDesk('market');
  return (
    <Panel title="Scanner context (dated)" wide note="Screen and alert output from the equity scanner engine. It runs on its own older fixture clock and its own fixture universe; it is context, not a live signal.">
      <Async state={state} label="scanner context">
        {(desk) => (
          <RunGuard desk={desk} kind="equity_scan">
            {(run) => {
              const result = run.result;
              const counts = obj(result.counts);
              const candidates = arr(result.candidates).map(obj);
              const alerts = arr(result.alerts).map(obj);
              const excluded = arr(result.excluded).map(obj);
              return (
                <>
                  <Notice tone="warn" title="Dated fixture:">
                    scanner clock <strong>{formatLondon(str(result.as_of))}</strong> — this is <em>not</em> the scenario clock above. Prices in this table are the scanner fixture's own.
                  </Notice>
                  <RunStamp run={run} extra={[
                    { label: 'Scanner as of', value: formatLondon(str(result.as_of)) },
                    { label: 'Units', value: 'price in GBP and in the native quote unit (GBX or GBP)' },
                    { label: 'Licence', value: str(result.data_licence) ?? '—' },
                  ]} />
                  <Kv columns={3} rows={Object.entries(counts).map(([key, value]) => [key.replace(/_/g, ' '), formatInteger(num(value))] as [string, string])} />
                  {candidates.length === 0 ? <EmptyState title="The scan returned no candidates." /> : (
                    <Table<Record<string, Json>>
                      caption={`Screen candidates (${candidates.length})`}
                      dense
                      rows={candidates}
                      rowKey={(c) => String(c.isin)}
                      columns={[
                        { key: 'rank', header: '#', numeric: true, cell: (c) => formatInteger(num(c.rank)) },
                        { key: 'ticker', header: 'Ticker', rowHeader: true, cell: (c) => str(c.ticker) },
                        { key: 'name', header: 'Name', cell: (c) => str(c.name) },
                        { key: 'sector', header: 'Sector', cell: (c) => str(c.sector) },
                        { key: 'px', header: 'Price (GBP)', numeric: true, cell: (c) => formatMoney(num(obj(c.metrics).price_gbp), 'GBP', 4) },
                        { key: 'pxn', header: 'Price (native)', numeric: true, cell: (c) => formatPrice(num(obj(c.metrics).price_native), str(obj(c.metrics).native_currency)) },
                        { key: 'mom', header: 'Momentum 20d', numeric: true, cell: (c) => formatPercentFraction(num(obj(c.metrics).momentum_20d), 2, { signed: true }) },
                        { key: 'rv', header: 'Rel. volume', numeric: true, cell: (c) => formatNumber(num(obj(c.metrics).rel_volume), 2) },
                        { key: 'adv', header: 'ADV value 20d', numeric: true, cell: (c) => formatMoney(num(obj(c.metrics).adv_value_gbp_20d), 'GBP', 0) },
                        { key: 'age', header: 'Quote age', numeric: true, cell: (c) => `${formatSeconds(num(obj(c.quote).age_seconds), 0)} / ${formatInteger(num(obj(c.quote).max_age_seconds))} s` },
                        { key: 'fresh', header: 'Freshness', cell: (c) => <StatusBadge status={obj(c.quote).is_fresh ? 'FRESH' : 'STALE'} tone={obj(c.quote).is_fresh ? 'good' : 'bad'} /> },
                        { key: 'fund', header: 'Fundamentals as of', cell: (c) => str(obj(c.fundamental).effective_date) },
                      ]}
                    />
                  )}
                  {alerts.length > 0 ? (
                    <Table<Record<string, Json>>
                      caption={`Scanner alerts (${alerts.length})`}
                      dense
                      rows={alerts}
                      rowKey={(a) => String(a.alert_id)}
                      columns={[
                        { key: 'rule', header: 'Rule', rowHeader: true, cell: (a) => str(a.rule_name) },
                        { key: 'ticker', header: 'Ticker', cell: (a) => str(a.ticker) },
                        { key: 'sev', header: 'Severity', cell: (a) => <StatusBadge status={str(a.severity)} /> },
                        { key: 'px', header: 'Price (GBP)', numeric: true, cell: (a) => formatMoney(num(a.price_gbp), 'GBP', 4) },
                        { key: 'age', header: 'Quote age', numeric: true, cell: (a) => formatSeconds(num(a.quote_age_seconds), 0) },
                        { key: 'asof', header: 'Alert as of', cell: (a) => formatLondon(str(a.as_of)) },
                        { key: 'dsl', wrap: true, header: 'Rule definition', cell: (a) => <Mono wrap>{str(a.rule_dsl)}</Mono> },
                      ]}
                    />
                  ) : <EmptyState title="No scanner alerts." />}
                  <h3>Excluded before metrics ({excluded.length})</h3>
                  {excluded.length === 0 ? <p className="muted">Nothing was excluded.</p> : <DataTree value={excluded} />}
                  <div className="cols-2">
                    <NoteList title="Limitations" items={strings(result.limitations)} />
                    <NoteList title="Assumptions" items={strings(result.assumptions)} />
                  </div>
                </>
              );
            }}
          </RunGuard>
        )}
      </Async>
    </Panel>
  );
}

export function MarketOverview() {
  const snapshot = useApi<MarketSnapshot>('/market/snapshots/current');
  return (
    <>
      <PageHeader title="Market Overview" lede="Synthetic snapshot quotes, FX rates, the instrument master and dated scanner context.">
        <FetchedAt at={snapshot.fetchedAt} />
        <button type="button" className="btn" onClick={snapshot.reload} disabled={snapshot.refreshing}>Refresh snapshot</button>
      </PageHeader>
      <Async state={snapshot} label="market snapshot" isEmpty={(d) => d.quotes.length === 0} empty={<EmptyState title="The snapshot contains no quotes." />}>
        {(data) => (
          <div className="grid">
            <QuotesPanel snapshot={data} />
            <FxPanel snapshot={data} />
          </div>
        )}
      </Async>
      <div className="grid">
        <InstrumentSearch />
        <ScannerPanel />
      </div>
    </>
  );
}
