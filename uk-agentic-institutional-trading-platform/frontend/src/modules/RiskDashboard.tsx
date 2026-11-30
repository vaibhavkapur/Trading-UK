import type { Json, RiskResponse, SiblingLimit, StressScenario } from '../api/types';
import { BarList } from '../components/Charts';
import { DataTree } from '../components/DataTree';
import { Table } from '../components/Table';
import { Async, BoolBadge, DataStamp, EmptyState, FetchedAt, Kv, Metric, MetricRow, MissingInputs, Mono, NoteList, Notice, PageHeader, Panel, StatusBadge, SyntheticTag } from '../components/ui';
import { formatDate, formatFixed, formatLondon, formatMoney, formatNumber, formatPercentFraction, formatSignedMoney, toFloat } from '../lib/format';
import { useApi } from '../lib/useApi';
import { ReservationTable } from './Compliance';
import { usePortfolios } from './shared';

function RiskBody({ data }: { data: RiskResponse }) {
  const report = data.report;
  const exposures = report.exposures;
  const v = exposures.var;
  const limitPct = Number(data.limits.portfolio_limits.max_single_name_weight_pct);
  const limit = Number.isFinite(limitPct) ? limitPct / 100 : undefined;
  const coverage = exposures.coverage;
  const backtest = v.backtest as Record<string, Json>;
  return (
    <div className="grid">
      <Panel title="Value at risk" wide>
        <DataStamp items={[
          { label: 'Report time', value: formatLondon(report.created_at) },
          { label: 'Report', value: <Mono>{report.report_id}</Mono> },
          { label: 'Portfolio snapshot', value: <Mono>{report.portfolio_snapshot_id}</Mono> },
          { label: 'Model', value: <>{report.model} <span className="muted">{report.model_version}</span></> },
          { label: 'Completeness', value: <BoolBadge value={report.complete} yes="COMPLETE" no="INCOMPLETE" /> },
          { label: 'Source', value: <>risk engine <SyntheticTag /></> },
        ]} />
        <MetricRow>
          <Metric
            label={`VaR ${formatPercentFraction(report.confidence, 0)} / ${report.horizon_days}-day`}
            value={<span data-testid="var">{formatMoney(report.var_base, 'GBP')}</span>}
            sub={`${v.method}; ${v.sign}`}
          />
          <Metric label="NAV" value={formatMoney(exposures.nav_base, 'GBP')} sub={`tie-out difference vs ledger ${formatMoney(exposures.nav_tie_out_difference, 'GBP')}`} />
          <Metric label="Gross exposure" value={formatMoney(exposures.gross_base, 'GBP')} sub={`gross leverage ${formatNumber(exposures.gross_leverage, 4)}×`} />
          <Metric label="Net exposure" value={formatMoney(exposures.net_base, 'GBP')} sub={`net leverage ${formatNumber(exposures.net_leverage, 4)}×`} />
          <Metric label="Cash" value={formatMoney(exposures.cash_base, 'GBP')} />
          <Metric label="Non-GBP net exposure" value={formatMoney(exposures.non_base_net_exposure_base, 'GBP')} sub={`${formatPercentFraction(exposures.non_base_net_pct_nav, 2)} of NAV`} />
        </MetricRow>
        <MissingInputs items={report.missing_inputs} />
        <Table
          caption="VaR and expected shortfall by method and confidence"
          dense
          rows={v.metrics}
          rowKey={(m) => `${m.method}-${m.confidence}`}
          columns={[
            { key: 'method', header: 'Method', rowHeader: true, cell: (m) => m.method.replace(/_/g, ' ') },
            { key: 'conf', header: 'Confidence', numeric: true, cell: (m) => formatPercentFraction(m.confidence, 0) },
            { key: 'h', header: 'Horizon', numeric: true, cell: (m) => `${m.horizon_days} day` },
            { key: 'var', header: 'VaR (GBP)', numeric: true, cell: (m) => formatFixed(m.var_base, 2) },
            { key: 'varp', header: 'VaR % NAV', numeric: true, cell: (m) => formatPercentFraction(m.var_pct_nav, 3) },
            { key: 'es', header: 'Expected shortfall (GBP)', numeric: true, cell: (m) => formatFixed(m.es_base, 2) },
            { key: 'esp', header: 'ES % NAV', numeric: true, cell: (m) => formatPercentFraction(m.es_pct_nav, 3) },
            { key: 'n', header: 'Sample', numeric: true, cell: (m) => String(m.sample_size) },
          ]}
        />
        <Kv columns={3} rows={[
          ['Return window', `${formatDate(v.window[0])} → ${formatDate(v.window[1])} (${v.observations} observations)`],
          ['Weighting / quantile', `${v.weighting}; ${v.quantile}`],
          ['Horizon scaling', v.horizon_scaling],
          ['Portfolio daily volatility', formatPercentFraction(v.portfolio_daily_vol, 3)],
          ['Backtest zone', <StatusBadge key="v" status={String(backtest.basel_zone ?? '')} />],
          ['Backtest exceptions', `${String(backtest.exceptions ?? '?')} observed vs ${String(backtest.expected_exceptions ?? '?')} expected over ${String(backtest.observations ?? '?')} days`],
        ]} />
        <Notice tone="info" title="Dated fixture:">
          return history and stress scenarios come from the risk engine's fixture (clock {formatLondon(exposures.sibling_fixtures.clock)}); positions and valuations are the current ledger snapshot.
        </Notice>
      </Panel>

      <Panel title="Single-name concentration vs limit" note={`Position market value as a share of NAV, against the policy limit of ${limitPct}% (illustrative).`}>
        {report.concentration.single_name.length === 0 ? <EmptyState title="No positions to concentrate." /> : (
          <>
            <BarList
              title="Single-name weight"
              measure="% of NAV"
              marker={limit !== undefined ? { value: limit, label: `policy limit ${limitPct}% of NAV` } : undefined}
              flagOverMarker="over limit"
              data={report.concentration.single_name.map((s) => ({ key: s.instrument_id, label: s.instrument_id, value: s.abs_pct_nav, display: formatPercentFraction(s.pct_nav, 2) }))}
            />
            <Table
              caption="Single-name concentration (table view)"
              dense
              rows={report.concentration.single_name}
              rowKey={(s) => s.instrument_id}
              columns={[
                { key: 'inst', header: 'Instrument', rowHeader: true, cell: (s) => <Mono>{s.instrument_id}</Mono> },
                { key: 'mv', header: 'Market value (GBP)', numeric: true, cell: (s) => formatFixed(s.market_value_base, 2) },
                { key: 'nav', header: '% of NAV', numeric: true, cell: (s) => formatPercentFraction(s.pct_nav, 2) },
                { key: 'gross', header: '% of gross', numeric: true, cell: (s) => formatPercentFraction(s.pct_gross, 2) },
                { key: 'lim', wrap: true, header: 'vs limit', cell: (s) => (limit === undefined ? '—' : <StatusBadge status={s.abs_pct_nav > limit ? 'OVER LIMIT' : 'WITHIN LIMIT'} tone={s.abs_pct_nav > limit ? 'bad' : 'good'} />) },
              ]}
            />
            <Kv columns={2} rows={[
              ['Largest single name', <span key="v" data-testid="max-single-name">{formatPercentFraction(report.concentration.max_single_name_pct_nav, 2)}</span>],
              ['Top 5 share of gross', formatPercentFraction(report.concentration.top_5_gross_pct, 2)],
              ['HHI (gross)', formatNumber(report.concentration.hhi_gross, 4)],
            ]} />
          </>
        )}
      </Panel>

      <Panel title="Exposures">
        {(['by_currency', 'by_asset_class'] as const).map((key) => (
          <Table
            key={key}
            caption={key === 'by_currency' ? 'Exposure by currency' : 'Exposure by asset class'}
            dense
            rows={exposures[key]}
            rowKey={(g) => g.group}
            columns={[
              { key: 'g', header: key === 'by_currency' ? 'Currency' : 'Asset class', rowHeader: true, cell: (g) => g.group },
              { key: 'long', header: 'Long (GBP)', numeric: true, cell: (g) => formatFixed(g.long_base, 2) },
              { key: 'short', header: 'Short (GBP)', numeric: true, cell: (g) => formatFixed(g.short_base, 2) },
              { key: 'net', header: 'Net (GBP)', numeric: true, cell: (g) => formatFixed(g.net_base, 2) },
              { key: 'pct', header: 'Net % NAV', numeric: true, cell: (g) => formatPercentFraction(g.net_pct_nav, 2) },
            ]}
          />
        ))}
        <Table
          caption="Exposure by sector"
          dense
          rows={report.concentration.by_sector}
          rowKey={(g) => g.group}
          columns={[
            { key: 'g', header: 'Sector', rowHeader: true, cell: (g) => g.group },
            { key: 'gross', header: 'Gross (GBP)', numeric: true, cell: (g) => formatFixed(g.gross_base, 2) },
            { key: 'pct', header: 'Gross % NAV', numeric: true, cell: (g) => formatPercentFraction(g.gross_pct_nav, 2) },
          ]}
        />
        <h3>Factor exposures (GBP)</h3>
        <DataTree value={exposures.factor_exposures_base as Json} />
      </Panel>

      <Panel title="Stress scenarios" wide note="Total stressed P&L (scenario P&L plus liquidity cost) on the current book. Synthetic and historical-replay shocks from the risk engine fixture.">
        {report.scenarios.length === 0 ? <EmptyState title="No stress scenarios were run." /> : (
          <>
            <BarList
              title="Total stressed P&L by scenario"
              measure="GBP P&L"
              diverging
              data={report.scenarios.map((s) => ({ key: s.scenario_id, label: s.name, value: toFloat(s.total_stressed_pnl_base), display: `${formatSignedMoney(s.total_stressed_pnl_base, 'GBP', 0)} (${formatPercentFraction(s.total_stressed_pnl_pct_nav, 2, { signed: true })})`, note: s.description }))}
            />
            <Table<StressScenario>
              caption="Stress scenarios (table view)"
              dense
              rows={report.scenarios}
              rowKey={(s) => s.scenario_id}
              columns={[
                { key: 'name', header: 'Scenario', rowHeader: true, cell: (s) => <>{s.name} <span className="muted">({s.category})</span></> },
                { key: 'pnl', header: 'Scenario P&L (GBP)', numeric: true, cell: (s) => formatFixed(s.pnl_base, 2, { signed: true }) },
                { key: 'liq', header: 'Liquidity cost (GBP)', numeric: true, cell: (s) => formatFixed(s.liquidity_cost_base, 2) },
                { key: 'tot', header: 'Total stressed (GBP)', numeric: true, cell: (s) => formatFixed(s.total_stressed_pnl_base, 2, { signed: true }) },
                { key: 'pct', header: '% NAV', numeric: true, cell: (s) => formatPercentFraction(s.total_stressed_pnl_pct_nav, 2, { signed: true }) },
                { key: 'worst', header: 'Largest loser', cell: (s) => (s.top_losers[0] ? `${s.top_losers[0][0]} ${formatFixed(s.top_losers[0][1], 0, { signed: true })}` : '—') },
                { key: 'cov', header: 'Coverage', cell: (s) => <BoolBadge value={s.complete} yes="COMPLETE" no="INCOMPLETE" /> },
              ]}
            />
          </>
        )}
      </Panel>

      <Panel title="Active limits" note={data.limits.note}>
        <DataStamp items={[{ label: 'Policy', value: <Mono>{data.limits.policy_version}</Mono> }, { label: 'Units', value: 'GBP, % or counts as named' }]} />
        <h3>Portfolio limits</h3>
        <DataTree value={data.limits.portfolio_limits as Json} />
        <h3>Pre-trade controls</h3>
        <DataTree value={data.limits.pretrade as Json} />
        <h3>Risk-engine limit checks (advisory)</h3>
        <Table<SiblingLimit>
          caption="Risk-engine limit checks"
          hideCaption
          dense
          rows={exposures.sibling_limits}
          rowKey={(l) => l.limit_id}
          columns={[
            { key: 'id', header: 'Limit', rowHeader: true, cell: (l) => <Mono>{l.limit_id}</Mono> },
            { key: 'metric', header: 'Metric', cell: (l) => l.metric.replace(/_/g, ' ') },
            { key: 'obs', header: 'Observed', numeric: true, cell: (l) => formatNumber(l.observed, 4) },
            { key: 'soft', header: 'Soft', numeric: true, cell: (l) => formatNumber(l.soft, 4) },
            { key: 'hard', header: 'Hard', numeric: true, cell: (l) => formatNumber(l.hard, 4) },
            { key: 'sev', header: 'Severity', cell: (l) => <StatusBadge status={l.severity} /> },
          ]}
        />
      </Panel>

      <Panel title="Reservation buckets" note="Cash and notional headroom held by proposals and consumed by fills.">
        <ReservationTable summary={data.limits.reservations} />
      </Panel>

      <Panel title="Coverage and assumptions" wide>
        <Kv columns={2} rows={[
          ['Risk-model coverage of gross', <span key="v" data-testid="coverage">{formatPercentFraction(coverage.covered_gross_pct, 2)}</span>],
          ['Uncovered instruments', coverage.uncovered.length === 0 ? 'none' : <DataTree key="v" value={coverage.uncovered} />],
          ['Minimum coverage required by policy', `${String(data.limits.portfolio_limits.min_risk_model_coverage_pct ?? '?')}%`],
          ['Non-linear instruments', v.nonlinear_instruments.length === 0 ? 'none in the ledger book' : v.nonlinear_instruments.join(', ')],
        ]} />
        <NoteList title="Assumptions" items={report.assumptions} />
      </Panel>
    </div>
  );
}

export function RiskDashboard() {
  const portfolios = usePortfolios();
  const portfolioId = portfolios.data?.items[0]?.portfolio_id;
  // The portfolio is passed explicitly: without it the API assumes the identity has exactly one portfolio.
  const risk = useApi<RiskResponse>(portfolioId ? `/risk/reports/current?portfolio_id=${encodeURIComponent(portfolioId)}` : null);
  return (
    <>
      <PageHeader title="Risk Dashboard" lede="Value at risk, exposures, concentration against limits, stress scenarios and reservation headroom for the paper portfolio.">
        <FetchedAt at={risk.fetchedAt} />
        <button type="button" className="btn" onClick={risk.reload} disabled={!portfolioId || risk.refreshing}>Recompute</button>
      </PageHeader>
      <Async state={portfolios} label="portfolios" isEmpty={(d) => d.items.length === 0} empty={<EmptyState title="No risk report available.">The signed-in account has no paper portfolio to measure.</EmptyState>}>
        {() => <Async state={risk} label="risk report">{(data) => <RiskBody data={data} />}</Async>}
      </Async>
    </>
  );
}
