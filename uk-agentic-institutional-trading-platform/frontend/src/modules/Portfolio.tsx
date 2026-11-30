import { useState } from 'react';
import { Link } from 'react-router-dom';
import type { Json, Page, PortfolioView, Position, Workflow, WorkflowListItem } from '../api/types';
import { BarList } from '../components/Charts';
import { Table } from '../components/Table';
import { Async, BoolBadge, DataStamp, EmptyState, FetchedAt, Kv, Metric, MetricRow, MissingInputs, Mono, NoteList, Notice, PageHeader, Panel, StatusBadge, SyntheticTag } from '../components/ui';
import { formatFixed, formatLondon, formatMoney, formatPercentFraction, formatPercentValue, formatPrice, formatQuantity, formatSignedMoney, signOf, sumDecimals, toFloat } from '../lib/format';
import { useApi } from '../lib/useApi';
import { arr, num, obj, str, strings, usePortfolios } from './shared';

function Positions({ view }: { view: PortfolioView }) {
  const base = view.snapshot.base_currency;
  return (
    <Table<Position>
      caption={`Positions (${view.snapshot.positions.length})`}
      hideCaption
      rows={view.snapshot.positions}
      rowKey={(p) => p.instrument_id}
      columns={[
        { key: 'sym', header: 'Symbol', rowHeader: true, cell: (p) => <><strong>{p.symbol}</strong> <span className="muted">{p.instrument_id}</span></> },
        { key: 'name', header: 'Name', cell: (p) => p.name },
        { key: 'qty', header: 'Quantity', numeric: true, cell: (p) => formatQuantity(p.quantity) },
        { key: 'cost', header: 'Avg cost (settle ccy)', numeric: true, cell: (p) => formatMoney(p.average_cost, p.settlement_currency, 4) },
        { key: 'basis', header: 'Cost basis', numeric: true, cell: (p) => formatMoney(p.cost_basis, p.settlement_currency) },
        { key: 'px', header: 'Price (quote unit)', numeric: true, cell: (p) => formatPrice(p.market_price, p.quote_unit) },
        { key: 'mv', header: `Market value (${base})`, numeric: true, cell: (p) => formatMoney(p.market_value_base, base) },
        { key: 'w', header: 'Weight', numeric: true, cell: (p) => formatPercentValue(p.weight_pct, 2) },
        { key: 'pnl', header: `Unrealised P&L (${base})`, numeric: true, cell: (p) => <span className={signOf(p.unrealised_pnl_base) < 0 ? 'neg' : signOf(p.unrealised_pnl_base) > 0 ? 'pos' : undefined}>{formatSignedMoney(p.unrealised_pnl_base, base)}</span> },
        { key: 'val', header: 'Valuation', cell: (p) => <StatusBadge status={p.valuation_status} /> },
      ]}
    />
  );
}

function allocation(view: PortfolioView) {
  const s = view.snapshot;
  const currencies = Array.from(new Set([...s.cash.map((c) => c.currency), ...s.positions.map((p) => p.settlement_currency)])).sort();
  const nav = toFloat(s.nav_base);
  return currencies.map((currency) => {
    const cash = sumDecimals(s.cash.filter((c) => c.currency === currency).map((c) => c.amount_base));
    const positions = sumDecimals(s.positions.filter((p) => p.settlement_currency === currency).map((p) => p.market_value_base));
    const total = sumDecimals([cash, positions]);
    return { currency, cash, positions, total, share: nav > 0 ? toFloat(total) / nav : 0 };
  });
}

function RebalancePreview() {
  const list = useApi<Page<WorkflowListItem>>('/workflows?limit=50');
  const latest = list.data?.items.length ? [...list.data.items].sort((a, b) => a.created_at.localeCompare(b.created_at)).at(-1) : undefined;
  const workflow = useApi<Workflow>(latest ? `/workflows/${encodeURIComponent(latest.workflow_id)}` : null);
  return (
    <Panel title="Rebalance preview (latest copilot workflow)" wide note="Candidate trades from the portfolio-manager role. They are proposals under the scenario mandate, not recommendations, and nothing here is an order.">
      <Async state={list} label="workflows" isEmpty={(page) => page.items.length === 0} empty={<EmptyState title="No rebalance preview yet.">Run a research request in the <Link to="/copilot">AI Copilot</Link> to produce a RebalanceProposal.</EmptyState>}>
        {() => (
          <Async state={workflow} label="rebalance proposal">
            {(wf) => {
              const rp = wf.outputs.RebalanceProposal;
              if (!rp) return <EmptyState title="The latest workflow has no RebalanceProposal output." />;
              const trades = arr(rp.candidate_trades).map(obj);
              const proposed = arr(obj(rp.proposed).allocation).map(obj);
              const baseline = new Map(arr(obj(rp.baseline).allocation).map(obj).map((row) => [String(row.instrument_id), row]));
              const constraints = arr(rp.constraints_checked).map(obj);
              const failed = constraints.filter((c) => c.passed !== true);
              return (
                <>
                  <DataStamp items={[
                    { label: 'Workflow', value: <Link to={`/copilot?wf=${encodeURIComponent(wf.workflow_id)}`}>{wf.workflow_id}</Link> },
                    { label: 'Workflow state', value: <StatusBadge status={wf.state} /> },
                    { label: 'As of', value: formatLondon(wf.created_at) },
                    { label: 'Portfolio snapshot', value: <Mono>{str(rp.portfolio_snapshot_id)}</Mono> },
                    { label: 'Estimated costs', value: formatMoney(num(rp.estimated_costs_gbp), 'GBP') },
                    { label: 'Units', value: 'weights as % of NAV; values in GBP' },
                  ]} />
                  {wf.state !== 'AWAITING_APPROVAL' ? <Notice tone="info">This preview is historical: the workflow is {wf.state}, and the snapshot it used predates any fills since.</Notice> : null}
                  {trades.length === 0 ? <EmptyState title="The optimiser proposed no trades." /> : (
                    <Table<Record<string, Json>>
                      caption={`Candidate trades (${trades.length})`}
                      dense
                      rows={trades}
                      rowKey={(t) => `${String(t.instrument_id)}-${String(t.side)}`}
                      columns={[
                        { key: 'inst', header: 'Instrument', rowHeader: true, cell: (t) => <Mono>{str(t.instrument_id)}</Mono> },
                        { key: 'side', header: 'Side', cell: (t) => <span className={`side side-${String(t.side).toLowerCase()}`}>{str(t.side)}</span> },
                        { key: 'qty', header: 'Quantity', numeric: true, cell: (t) => formatQuantity(num(t.quantity)) },
                        { key: 'type', header: 'Type', cell: (t) => str(t.order_type) },
                        { key: 'why', wrap: true, header: 'Rationale', cell: (t) => str(t.rationale) },
                      ]}
                    />
                  )}
                  <Table<Record<string, Json>>
                    caption="Baseline vs proposed allocation"
                    dense
                    rows={proposed}
                    rowKey={(r) => String(r.instrument_id)}
                    columns={[
                      { key: 'inst', header: 'Instrument', rowHeader: true, cell: (r) => <Mono>{str(r.instrument_id)}</Mono> },
                      { key: 'cur', header: 'Current weight', numeric: true, cell: (r) => formatPercentFraction(num(baseline.get(String(r.instrument_id))?.weight), 2) },
                      { key: 'new', header: 'Proposed weight', numeric: true, cell: (r) => formatPercentFraction(num(r.weight), 2) },
                      { key: 'chg', header: 'Change', numeric: true, cell: (r) => formatPercentFraction(num(r.weight_change), 2, { signed: true }) },
                      { key: 'val', header: 'Proposed value (GBP)', numeric: true, cell: (r) => formatMoney(num(r.value_gbp), 'GBP', 0) },
                    ]}
                  />
                  <p>Constraints checked: {constraints.length} · failed: {failed.length} {failed.length === 0 ? <StatusBadge status="PASS" /> : <StatusBadge status="FAIL" tone="bad" />}</p>
                  <div className="cols-2">
                    <NoteList title="Observed" items={strings(rp.observed)} />
                    <NoteList title="Assumptions" items={strings(rp.assumptions)} />
                  </div>
                  <MissingInputs items={strings(rp.missing_inputs)} />
                </>
              );
            }}
          </Async>
        )}
      </Async>
    </Panel>
  );
}

function PortfolioBody({ view }: { view: PortfolioView }) {
  const s = view.snapshot;
  const base = s.base_currency;
  const alloc = allocation(view);
  const cashBase = sumDecimals(s.cash.map((c) => c.amount_base));
  const positionsBase = sumDecimals(s.positions.map((p) => p.market_value_base));
  const unrealised = sumDecimals(s.positions.map((p) => p.unrealised_pnl_base));
  return (
    <div className="grid">
      <Panel title="Net asset value" wide>
        <DataStamp items={[
          { label: 'As of', value: view.as_of_london },
          { label: 'Base currency', value: base },
          { label: 'Snapshot', value: <Mono>{s.snapshot_id}</Mono> },
          { label: 'Market snapshot', value: <Mono>{s.market_snapshot_id}</Mono> },
          { label: 'Valuation', value: <BoolBadge value={s.complete} yes="COMPLETE" no="INCOMPLETE" /> },
          { label: 'Source', value: <>ledger (double entry) <SyntheticTag /></> },
        ]} />
        <MetricRow>
          <Metric label="NAV" value={<span data-testid="nav">{formatMoney(s.nav_base, base)}</span>} sub="ledger NAV, base currency" />
          <Metric label="Cash (all currencies)" value={formatMoney(cashBase, base)} sub="sum of cash balances in GBP, computed in the UI" />
          <Metric label="Positions market value" value={formatMoney(positionsBase, base)} sub="sum of position values, computed in the UI" />
          <Metric label="Unrealised P&L" value={formatSignedMoney(unrealised, base)} sub="sum of positions, computed in the UI" tone={signOf(unrealised) < 0 ? 'bad' : undefined} />
          <Metric label="Realised P&L" value={formatSignedMoney(s.realised_pnl_base, base)} />
          <Metric label="Fees expensed" value={formatMoney(s.fees_base, base)} />
          <Metric label="Pending exposure" value={formatMoney(s.pending_exposure_base, base)} sub="held by open reservations" />
        </MetricRow>
        <MissingInputs items={s.missing_inputs} />
        <p className="muted">{view.description}</p>
        <p className="muted">Valuation policy: {s.valuation_policy}</p>
        <p className="muted">FX references: {s.fx_refs.join(' · ') || 'none'}</p>
      </Panel>

      <Panel title="Cash by currency">
        {s.cash.length === 0 ? <EmptyState title="No cash balances." /> : (
          <Table
            caption="Cash by currency"
            hideCaption
            rows={s.cash}
            rowKey={(c) => c.currency}
            columns={[
              { key: 'ccy', header: 'Currency', rowHeader: true, cell: (c) => c.currency },
              { key: 'native', header: 'Balance (native)', numeric: true, cell: (c) => formatMoney(c.amount, c.currency) },
              { key: 'reserved', header: 'Reserved (native)', numeric: true, cell: (c) => formatMoney(c.reserved, c.currency) },
              { key: 'base', header: `Balance (${base})`, numeric: true, cell: (c) => formatMoney(c.amount_base, base) },
            ]}
          />
        )}
      </Panel>

      <Panel title="Currency allocation" note="Cash plus position market value by settlement currency, as a share of ledger NAV. Subtotals are computed in the UI from the API values in the tables.">
        <BarList
          title="Allocation by currency"
          measure="share of NAV"
          max={1}
          data={alloc.map((a) => ({ key: a.currency, label: a.currency, value: a.share, display: `${formatPercentFraction(a.share, 2)} · ${formatMoney(a.total, base, 0)}` }))}
        />
        <Table
          caption="Currency allocation (table view)"
          dense
          rows={alloc}
          rowKey={(a) => a.currency}
          columns={[
            { key: 'ccy', header: 'Currency', rowHeader: true, cell: (a) => a.currency },
            { key: 'cash', header: `Cash (${base})`, numeric: true, cell: (a) => formatFixed(a.cash, 2) },
            { key: 'pos', header: `Positions (${base})`, numeric: true, cell: (a) => formatFixed(a.positions, 2) },
            { key: 'tot', header: `Total (${base})`, numeric: true, cell: (a) => formatFixed(a.total, 2) },
            { key: 'share', header: 'Share of NAV', numeric: true, cell: (a) => formatPercentFraction(a.share, 2) },
          ]}
        />
      </Panel>

      <Panel title="Positions" wide note="Average cost is per share in the settlement currency; the market price is in the instrument's quote unit (GBX = pence).">
        {s.positions.length === 0 ? <EmptyState title="The portfolio holds no positions." /> : <Positions view={view} />}
      </Panel>

      <Panel title="Ledger reconciliation">
        <Kv rows={[
          ['Trial balance', <BoolBadge key="v" value={view.reconciliation.balanced} yes="BALANCED" no="UNBALANCED" />],
          ['Journal entries', String(view.reconciliation.journal_entries)],
          ...Object.entries(view.reconciliation.trial_balance).map(([currency, value]) => [`Debits − credits (${currency})`, formatMoney(value, currency)] as [string, string]),
        ]} />
        <p className="muted">A balanced ledger shows zero in every currency.</p>
      </Panel>

      <Panel title="Overlays — analytics only, not in ledger NAV" note={view.overlays.note ?? 'Overlay exposures are analysed by their desks. They are not posted to the ledger and are not part of the NAV above.'}>
        <Notice tone="warn" title="Not in NAV:">the gilt ladder and derivatives below are hypothetical overlays under evaluation.</Notice>
        <h3>Gilt ladder</h3>
        {view.overlays.gilt_ladder.length === 0 ? <p className="muted">No gilt ladder overlay.</p> : (
          <Table
            caption="Gilt ladder overlay"
            hideCaption
            dense
            rows={view.overlays.gilt_ladder}
            rowKey={(g) => g.instrument_id}
            columns={[
              { key: 'inst', header: 'Gilt', rowHeader: true, cell: (g) => <Mono>{g.instrument_id}</Mono> },
              { key: 'nom', header: 'Nominal (GBP)', numeric: true, cell: (g) => formatMoney(g.nominal, 'GBP', 0) },
              { key: 'why', wrap: true, header: 'Purpose', cell: (g) => g.purpose },
            ]}
          />
        )}
        <p><Link to="/fixed-income">Open the Fixed Income Desk</Link></p>
        <h3>Derivatives</h3>
        {view.overlays.derivatives.length === 0 ? <p className="muted">No derivatives overlay.</p> : (
          <Table
            caption="Derivatives overlay"
            hideCaption
            dense
            rows={view.overlays.derivatives}
            rowKey={(d) => d.instrument_id}
            columns={[
              { key: 'inst', header: 'Contract', rowHeader: true, cell: (d) => <Mono>{d.instrument_id}</Mono> },
              { key: 'qty', header: 'Quantity (contracts / lots)', numeric: true, cell: (d) => formatQuantity(d.quantity) },
              { key: 'why', wrap: true, header: 'Purpose', cell: (d) => d.purpose },
            ]}
          />
        )}
        <p><Link to="/options">Options Analytics</Link> · <Link to="/commodities">Commodities Desk</Link></p>
      </Panel>

      <RebalancePreview />
    </div>
  );
}

export function PortfolioManager() {
  const portfolios = usePortfolios();
  const [chosen, setChosen] = useState('');
  const items = portfolios.data?.items ?? [];
  const portfolioId = chosen || items[0]?.portfolio_id || '';
  const view = useApi<PortfolioView>(portfolioId ? `/portfolios/${encodeURIComponent(portfolioId)}` : null);
  return (
    <>
      <PageHeader title="Portfolio Manager" lede="Ledger NAV, cash, positions and reconciliation for the paper portfolio, with analytics-only overlays kept separate.">
        {items.length > 1 ? (
          <label className="field-inline">Portfolio
            <select value={portfolioId} onChange={(e) => setChosen(e.target.value)}>
              {items.map((p) => <option key={p.portfolio_id} value={p.portfolio_id}>{p.portfolio_id}</option>)}
            </select>
          </label>
        ) : null}
        <FetchedAt at={view.fetchedAt} />
        <button type="button" className="btn" onClick={view.reload} disabled={!portfolioId || view.refreshing}>Refresh</button>
      </PageHeader>
      <Async state={portfolios} label="portfolios" isEmpty={(d) => d.items.length === 0} empty={<EmptyState title="No portfolio is visible to this identity.">The signed-in account has no paper portfolio. Switch to an identity on ACC-DEMO-GBP-001.</EmptyState>}>
        {() => <Async state={view} label="portfolio">{(data) => <PortfolioBody view={data} />}</Async>}
      </Async>
    </>
  );
}
