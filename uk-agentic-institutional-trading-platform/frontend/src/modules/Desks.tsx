import type { Json } from '../api/types';
import { BarList } from '../components/Charts';
import { DataTree } from '../components/DataTree';
import { Table } from '../components/Table';
import { Async, BoolBadge, EmptyState, Kv, Metric, MetricRow, Mono, NoteList, Notice, PageHeader, Panel, StatusBadge } from '../components/ui';
import { formatDate, formatFixed, formatInteger, formatLondon, formatMoney, formatNumber, formatPercentFraction, formatPercentValue, formatPrice, formatQuantity, formatSignedMoney, toFloat } from '../lib/format';
import { RunGuard, RunStamp, arr, num, obj, str, strings, useDesk } from './shared';

type Row = Record<string, Json>;

// ================================================================ Options

export function OptionsAnalytics() {
  const state = useDesk('options');
  return (
    <>
      <PageHeader title="Options Analytics" lede="European option model price, Greeks, implied volatility and put-call parity for the index hedge overlay." />
      <Notice tone="warn" title="Model price, not a tradable quote.">
        Everything on this page is a Black-Scholes-Merton model output on stated, illustrative inputs. The option is an analytics-only overlay: it is not in the ledger and cannot be traded here.
      </Notice>
      <Async state={state} label="option analytics">
        {(desk) => (
          <RunGuard desk={desk} kind="option_analytics">
            {(run) => {
              const r = run.result;
              const mp = obj(r.model_price);
              const greeks = obj(mp.greeks);
              const units = obj(obj(mp.assumptions).greek_units);
              const iv = obj(r.implied_vol_from_fixture_quote);
              const parity = obj(r.parity);
              const inputs = obj(mp.inputs);
              const warnings = strings(mp.warnings);
              const ccy = str(mp.currency) ?? 'GBP';
              return (
                <div className="grid">
                  <Panel title="Model price" wide>
                    <RunStamp run={run} extra={[
                      { label: 'Valuation time', value: formatLondon(str(mp.valuation_time)) },
                      { label: 'Contract', value: <Mono>{str(r.instrument_id)}</Mono> },
                      { label: 'Units', value: `price in index points; contract value in ${ccy}` },
                      { label: 'Tradable', value: <BoolBadge value={mp.tradable === true} yes="TRADABLE" no="NOT TRADABLE" noTone="warn" /> },
                    ]} />
                    <MetricRow>
                      <Metric label="Model unit price" value={<span data-testid="option-unit-price">{formatNumber(num(mp.unit_price), 4)}</span>} unit="index points" sub="model price, not a quote" />
                      <Metric label="Contract value" value={formatMoney(num(mp.contract_value), ccy)} sub={`unit price × multiplier ${str(mp.multiplier) ?? '?'}`} />
                      <Metric label="Intrinsic value" value={formatNumber(num(mp.intrinsic_value), 4)} unit="points" />
                      <Metric label="Time value" value={formatNumber(num(mp.time_value), 4)} unit="points" />
                      <Metric label="Forward" value={formatNumber(num(mp.forward_price), 2)} unit="points" />
                    </MetricRow>
                    <Kv columns={3} rows={[
                      ['Type / strike', `${str(mp.option_type) ?? ''} ${formatQuantity(num(mp.strike))}`],
                      ['Expiry', formatLondon(str(mp.expiry))],
                      ['Time to expiry', `${formatNumber(num(mp.time_to_expiry_years), 4)} years`],
                      ['Spot input', formatNumber(num(inputs.spot_or_forward), 2)],
                      ['Volatility input', formatPercentFraction(num(inputs.volatility), 2)],
                      ['Risk-free rate input', formatPercentFraction(num(inputs.risk_free_rate), 2)],
                      ['Dividend yield input', formatPercentFraction(num(inputs.dividend_yield), 2)],
                      ['Discount factor', formatNumber(num(mp.discount_factor), 6)],
                      ['Model', str(mp.model) ?? ''],
                    ]} />
                    <p className="muted">{str(mp.disclaimer)} {str(r.source_note)}</p>
                    {warnings.length > 0
                      ? <Notice tone="warn" role="alert" title={`Model warnings (${warnings.length}):`}><ul className="tight">{warnings.map((w) => <li key={w}>{w}</li>)}</ul></Notice>
                      : <p className="muted"><span aria-hidden="true">✓ </span>Model warnings: none raised by the engine for these inputs.</p>}
                  </Panel>
                  <Panel title="Greeks" note="Per one option unit, in the units stated by the engine.">
                    <Table<[string, Json]>
                      caption="Greeks"
                      hideCaption
                      rows={Object.entries(greeks)}
                      rowKey={([name]) => name}
                      columns={[
                        { key: 'g', header: 'Greek', rowHeader: true, cell: ([name]) => name.replace(/_/g, ' ') },
                        { key: 'v', header: 'Value', numeric: true, cell: ([, value]) => formatNumber(num(value), 6) },
                        { key: 'u', header: 'Unit', cell: ([name]) => str(units[name.split('_')[0] ?? name]) ?? <span className="muted">see engine notes</span> },
                      ]}
                    />
                  </Panel>
                  <Panel title="Implied volatility from the fixture quote" note="Solved from the synthetic fixture quote mid; the quote itself is a fixture input, not a market price.">
                    <Kv rows={[
                      ['Fixture quote mid', `${formatNumber(num(r.fixture_quote_mid), 2)} index points`],
                      ['Implied volatility', <span key="v" data-testid="implied-vol">{formatPercentFraction(num(iv.implied_volatility), 4)}</span>],
                      ['Model price at implied vol', formatNumber(num(iv.model_price), 6)],
                      ['Solver', `${str(iv.method) ?? ''}, ${formatInteger(num(iv.iterations))} iterations`],
                      ['No-arbitrage bounds', `${formatNumber(num(obj(iv.no_arbitrage_bounds).lower), 2)} to ${formatNumber(num(obj(iv.no_arbitrage_bounds).upper), 2)}`],
                      ['Tradable', <BoolBadge key="v" value={iv.tradable === true} yes="TRADABLE" no="NOT TRADABLE" noTone="warn" />],
                    ]} />
                  </Panel>
                  <Panel title="Put-call parity check">
                    <Kv rows={[
                      ['Parity holds', <span key="v" data-testid="parity"><BoolBadge value={parity.parity_holds === true} yes="HOLDS" no="VIOLATED" /></span>],
                      ['Call − put', formatNumber(num(parity.call_minus_put), 6)],
                      ['Discounted forward − strike', formatNumber(num(parity.discounted_forward_minus_strike), 6)],
                      ['Parity error', <DataTree key="v" value={parity.parity_error} />],
                      ['Tolerance', <DataTree key="v" value={parity.parity_tolerance} />],
                      ['Implied-vol round trip', <BoolBadge key="v" value={parity.round_trip_holds === true} yes="HOLDS" no="FAILS" />],
                      ['Call price / put price', `${formatNumber(num(parity.call_price), 4)} / ${formatNumber(num(parity.put_price), 4)}`],
                    ]} />
                  </Panel>
                  <Panel title="Model assumptions" wide>
                    <DataTree value={obj(mp.assumptions)} collapseFrom={1} />
                  </Panel>
                </div>
              );
            }}
          </RunGuard>
        )}
      </Async>
    </>
  );
}

// ================================================================ Fixed income

const TENOR_ORDER = ['2Y', '5Y', '10Y', '20Y', '30Y'];

export function FixedIncomeDesk() {
  const state = useDesk('fixed-income');
  return (
    <>
      <PageHeader title="Fixed Income Desk" lede="Gilt ladder overlay: clean, dirty and accrued values, DV01, key-rate DV01 and parallel curve shocks." />
      <Notice tone="warn" title="Analytics only:">the gilt ladder is an overlay under evaluation. It is not posted to the ledger and is not in ledger NAV.</Notice>
      <Async state={state} label="gilt analytics">
        {(desk) => (
          <RunGuard desk={desk} kind="gilt_analytics">
            {(run) => {
              const r = run.result;
              const pf = obj(r.portfolio);
              const fixture = obj(pf.fixture);
              const positions = arr(pf.positions).map(obj);
              const shocks = arr(r.curve_shocks).map(obj);
              const krd = obj(pf.key_rate_dv01);
              const tenors = [...TENOR_ORDER.filter((t) => t in krd), ...Object.keys(krd).filter((t) => !TENOR_ORDER.includes(t))];
              const ccy = str(pf.currency) ?? 'GBP';
              const breaches = arr(pf.limit_breaches);
              return (
                <div className="grid">
                  <Panel title="Gilt portfolio" wide>
                    <RunStamp run={run} extra={[
                      { label: 'Fixture clock', value: formatLondon(str(fixture.clock)) },
                      { label: 'Trade / settlement', value: `${formatDate(str(pf.trade_date))} / ${formatDate(str(pf.settlement_date))}` },
                      { label: 'Units', value: `prices per 100 nominal; values and DV01 in ${ccy}` },
                      { label: 'Curve', value: <Mono>{str(fixture.curve_id)}</Mono> },
                    ]} />
                    <Notice tone="info" title="Dated fixture:">valued on the gilt engine's own clock and curve ({formatDate(str(fixture.curve_valuation_date))}), not the scenario clock.</Notice>
                    <MetricRow>
                      <Metric label="Total dirty value" value={formatMoney(num(pf.total_dirty_value), ccy)} />
                      <Metric label="Total clean value" value={formatMoney(num(pf.total_clean_value), ccy)} />
                      <Metric label="Accrued interest" value={formatMoney(num(pf.total_accrued_value), ccy)} />
                      <Metric label="Portfolio DV01" value={<span data-testid="portfolio-dv01">{formatMoney(num(pf.total_dv01), ccy)}</span>} sub="value change per 1 bp parallel shift" />
                      <Metric label="Total nominal" value={formatMoney(num(pf.total_nominal), ccy, 0)} />
                      <Metric label="Weighted modified duration" value={formatNumber(num(pf.weighted_modified_duration), 2)} unit="years" />
                      <Metric label="Weighted yield to maturity" value={formatPercentFraction(num(pf.weighted_ytm), 3)} />
                    </MetricRow>
                    <p className="muted">{str(r.source_note)}</p>
                    {breaches.length > 0 ? <Notice tone="bad" role="alert" title="Limit breaches:"><DataTree value={breaches} /></Notice> : <p className="muted"><span aria-hidden="true">✓ </span>Engine limit breaches: none.</p>}
                  </Panel>
                  <Panel title="Positions" wide note="Clean, dirty and accrued prices are per 100 nominal.">
                    {positions.length === 0 ? <EmptyState title="The gilt portfolio has no positions." /> : (
                      <Table<Row>
                        caption={`Gilt positions (${positions.length})`}
                        hideCaption
                        rows={positions}
                        rowKey={(p) => String(p.position_id)}
                        columns={[
                          { key: 'gilt', header: 'Gilt', rowHeader: true, cell: (p) => <><strong>{str(p.short_name)}</strong> <span className="muted">{str(p.isin)}</span></> },
                          { key: 'nom', header: `Nominal (${ccy})`, numeric: true, cell: (p) => formatFixed(num(p.nominal), 0) },
                          { key: 'clean', header: 'Clean price', numeric: true, cell: (p) => formatFixed(num(p.clean_price), 4) },
                          { key: 'acc', header: 'Accrued', numeric: true, cell: (p) => formatFixed(num(p.accrued_interest), 4) },
                          { key: 'dirty', header: 'Dirty price', numeric: true, cell: (p) => formatFixed(num(p.dirty_price), 4) },
                          { key: 'dv', header: `Dirty value (${ccy})`, numeric: true, cell: (p) => formatFixed(num(p.dirty_value), 2) },
                          { key: 'ytm', header: 'Yield to maturity', numeric: true, cell: (p) => formatPercentFraction(num(p.yield_to_maturity), 3) },
                          { key: 'md', header: 'Mod. duration', numeric: true, cell: (p) => formatNumber(num(p.modified_duration), 2) },
                          { key: 'dv01', header: `DV01 (${ccy})`, numeric: true, cell: (p) => formatFixed(num(p.dv01), 2) },
                          { key: 'cpn', header: 'Next coupon', cell: (p) => formatDate(str(p.next_coupon_date)) },
                          { key: 'xd', header: 'Ex-dividend', cell: (p) => <BoolBadge value={p.is_ex_dividend === true} yes="EX-DIV" no="CUM-DIV" yesTone="warn" noTone="neutral" /> },
                        ]}
                        footer={(
                          <tr>
                            <th scope="row">Portfolio</th>
                            <td className="num">{formatFixed(num(pf.total_nominal), 0)}</td>
                            <td colSpan={3} />
                            <td className="num">{formatFixed(num(pf.total_dirty_value), 2)}</td>
                            <td className="num">{formatPercentFraction(num(pf.weighted_ytm), 3)}</td>
                            <td className="num">{formatNumber(num(pf.weighted_modified_duration), 2)}</td>
                            <td className="num">{formatFixed(num(pf.total_dv01), 2)}</td>
                            <td colSpan={2} />
                          </tr>
                        )}
                      />
                    )}
                  </Panel>
                  <Panel title="Key-rate DV01" note={`Portfolio DV01 split by curve tenor, ${ccy} per 1 bp.`}>
                    <BarList
                      title="Key-rate DV01 by tenor"
                      measure={`${ccy} per 1 bp`}
                      data={tenors.map((t) => ({ key: t, label: t, value: toFloat(num(krd[t])), display: formatMoney(num(krd[t]), ccy) }))}
                    />
                    <Table<Row>
                      caption="Key-rate DV01 per position (table view)"
                      dense
                      rows={positions}
                      rowKey={(p) => String(p.position_id)}
                      columns={[
                        { key: 'gilt', header: 'Gilt', rowHeader: true, cell: (p) => str(p.short_name) },
                        ...tenors.map((t) => ({ key: t, header: t, numeric: true, cell: (p: Row) => formatFixed(num(obj(p.key_rate_dv01)[t]), 2) })),
                      ]}
                      footer={(
                        <tr>
                          <th scope="row">Portfolio</th>
                          {tenors.map((t) => <td key={t} className="num">{formatFixed(num(krd[t]), 2)}</td>)}
                        </tr>
                      )}
                    />
                  </Panel>
                  <Panel title="Curve shocks" note="Full revaluation off a parallel-shifted curve.">
                    {shocks.length === 0 ? <EmptyState title="No curve shocks were run." /> : (
                      <>
                        <BarList
                          title="P&L under parallel curve shifts"
                          measure={`${ccy} P&L`}
                          diverging
                          data={shocks.map((s) => ({ key: String(s.scenario), label: `${formatFixed(num(s.shift_bp), 0, { signed: true })} bp`, value: toFloat(num(s.pnl)), display: formatSignedMoney(num(s.pnl), ccy) }))}
                        />
                        <Table<Row>
                          caption="Curve shocks (table view)"
                          dense
                          rows={shocks}
                          rowKey={(s) => String(s.scenario)}
                          columns={[
                            { key: 'sc', header: 'Scenario', rowHeader: true, cell: (s) => str(s.scenario) },
                            { key: 'shift', header: 'Shift', numeric: true, cell: (s) => `${formatFixed(num(s.shift_bp), 0, { signed: true })} bp` },
                            { key: 'base', header: `Base dirty value (${ccy})`, numeric: true, cell: (s) => formatFixed(num(s.base_dirty_value), 2) },
                            { key: 'stressed', header: `Stressed value (${ccy})`, numeric: true, cell: (s) => formatFixed(num(s.stressed_dirty_value), 2) },
                            { key: 'pnl', header: `P&L (${ccy})`, numeric: true, cell: (s) => formatFixed(num(s.pnl), 2, { signed: true }) },
                            { key: 'pct', header: 'P&L %', numeric: true, cell: (s) => formatPercentValue(num(s.pnl_pct), 3, { signed: true }) },
                            { key: 'taylor', header: 'DV01 + convexity estimate', numeric: true, cell: (s) => formatFixed(num(s.taylor_approx_pnl), 2, { signed: true }) },
                          ]}
                        />
                        <p className="muted">Method: {str(shocks[0]?.method)}</p>
                      </>
                    )}
                  </Panel>
                  <Panel title="Conventions" wide>
                    <DataTree value={{ conventions: pf.conventions ?? null, fixture }} collapseFrom={2} />
                  </Panel>
                </div>
              );
            }}
          </RunGuard>
        )}
      </Async>
    </>
  );
}

// ================================================================ FX

export function FxDesk() {
  const state = useDesk('fx');
  return (
    <>
      <PageHeader title="FX Trading Desk" lede="FX rates with explicit direction, the portfolio's currency exposure, and a GBP strategy replay with its costs." />
      <Async state={state} label="FX desk" hint="The first load replays the FX strategy and can take 5–8 seconds.">
        {(desk) => {
          const base = desk.base_currency ?? 'GBP';
          const exposure = Object.entries(desk.currency_exposure ?? {});
          const nav = toFloat(desk.nav_base);
          return (
            <div className="grid">
              <Panel title="FX rates" note={desk.convention ?? 'The rate is units of the quote currency per one unit of the base currency.'}>
                {(desk.fx_rates ?? []).length === 0 ? <EmptyState title="The desk returned no FX rates." /> : (
                  <Table
                    caption="FX rates"
                    hideCaption
                    rows={desk.fx_rates ?? []}
                    rowKey={(r) => `${r.base}${r.quote}`}
                    columns={[
                      { key: 'pair', header: 'Pair', rowHeader: true, cell: (r) => `${r.base}/${r.quote}` },
                      { key: 'dir', header: 'Direction', cell: (r) => <span data-testid={`fx-${r.base}${r.quote}`}>1 {r.base} = {formatPrice(r.mid, r.quote, 4)}</span> },
                      { key: 'bid', header: 'Bid', numeric: true, cell: (r) => formatPrice(r.bid, null, 4) },
                      { key: 'ask', header: 'Ask', numeric: true, cell: (r) => formatPrice(r.ask, null, 4) },
                      { key: 'ts', header: 'Rate time', cell: (r) => formatLondon(r.timestamp) },
                      { key: 'src', header: 'Source', cell: (r) => <Mono>{r.source_id}</Mono> },
                    ]}
                  />
                )}
              </Panel>
              <Panel title="Currency exposure (ledger)" note={`Cash and position market value by currency, converted to ${base}. Ledger NAV ${formatMoney(desk.nav_base, base)}.`}>
                {exposure.length === 0 ? <EmptyState title="No currency exposure for this account." /> : (
                  <>
                    <Table
                      caption="Currency exposure"
                      hideCaption
                      rows={exposure}
                      rowKey={([ccy]) => ccy}
                      columns={[
                        { key: 'ccy', header: 'Currency', rowHeader: true, cell: ([ccy]) => ccy },
                        { key: 'cashn', header: 'Cash (native)', numeric: true, cell: ([ccy, e]) => formatMoney(e.cash_native, ccy) },
                        { key: 'cashb', header: `Cash (${base})`, numeric: true, cell: ([, e]) => formatMoney(e.cash_base, base) },
                        { key: 'pos', header: `Positions (${base})`, numeric: true, cell: ([, e]) => formatMoney(e.positions_base, base) },
                      ]}
                    />
                    <BarList
                      title="Positions vs cash by currency"
                      measure={`${base} value (cash and positions listed separately)`}
                      max={nav > 0 ? nav : undefined}
                      data={exposure.flatMap(([ccy, e]) => [
                        { key: `${ccy}-pos`, label: `${ccy} positions`, value: toFloat(e.positions_base), display: formatMoney(e.positions_base, base, 0) },
                        { key: `${ccy}-cash`, label: `${ccy} cash`, value: toFloat(e.cash_base), display: formatMoney(e.cash_base, base, 0) },
                      ])}
                    />
                  </>
                )}
              </Panel>
              <RunGuard desk={desk} kind="gbp_fx_strategy">
                {(run) => {
                  const r = run.result;
                  const res = obj(r.results);
                  const perf = obj(res.performance);
                  const pnl = obj(res.pnl_gbp);
                  const costs = obj(res.costs_gbp);
                  const pairs = Object.entries(obj(res.by_pair)).map(([pair, v]) => ({ pair, ...obj(v) })) as Array<Row & { pair: string }>;
                  const folds = arr(obj(res.walk_forward).folds).map(obj);
                  return (
                    <>
                      <Panel title="Strategy replay summary" wide note="A replay of the FX engine on its own synthetic 4-hour fixture. It is not the portfolio's FX and nothing here is a tradable rate.">
                        <RunStamp run={run} extra={[
                          { label: 'Strategy', value: str(r.strategy) ?? '' },
                          { label: 'Train period', value: `${formatDate(str(r.train_start))} → ${formatDate(str(r.train_end))}` },
                          { label: 'Test period', value: `${formatDate(str(r.test_start))} → ${formatDate(str(r.test_end))}` },
                          { label: 'Fixture clock', value: formatLondon(str(res.fixture_clock_utc)) },
                          { label: 'Units', value: 'P&L and costs in GBP; returns as % of initial cash' },
                        ]} />
                        <MetricRow>
                          <Metric label="Net P&L" value={formatSignedMoney(num(pnl.net_pnl), 'GBP')} />
                          <Metric label="Total return" value={formatPercentFraction(num(perf.total_return), 2, { signed: true })} />
                          <Metric label="Sharpe ratio" value={formatNumber(num(perf.sharpe_ratio), 2)} />
                          <Metric label="Max drawdown" value={formatPercentFraction(num(perf.max_drawdown), 2)} />
                          <Metric label="Trades" value={formatInteger(num(perf.trade_count))} />
                          <Metric label="Cash reconciliation" value={<BoolBadge value={pnl.reconciliation_ok === true} yes="RECONCILED" no="BREAK" />} />
                        </MetricRow>
                        <h3>Costs</h3>
                        <Kv columns={2} rows={[
                          ['Spread cost', formatMoney(num(costs.spread_cost), 'GBP')],
                          ['Slippage cost', formatMoney(num(costs.slippage_cost), 'GBP')],
                          ['Transaction cost (spread + slippage)', <span key="v" data-testid="fx-transaction-cost">{formatMoney(num(costs.transaction_cost), 'GBP')}</span>],
                          ['Financing / rollover P&L (negative = cost)', formatSignedMoney(num(costs.financing_rollover_pnl), 'GBP')],
                          ['Rollover events', formatInteger(num(costs.rollover_events))],
                        ]} />
                        <p className="muted">{str(costs.note)}</p>
                        <Table<Row & { pair: string }>
                          caption="Replay by pair"
                          dense
                          rows={pairs}
                          rowKey={(p) => p.pair}
                          columns={[
                            { key: 'pair', header: 'Pair', rowHeader: true, cell: (p) => p.pair },
                            { key: 'conv', wrap: true, header: 'Price convention', cell: (p) => str(p.price_convention) },
                            { key: 'fills', header: 'Fills', numeric: true, cell: (p) => formatInteger(num(p.fills)) },
                            { key: 'pnl', header: 'Realised P&L (GBP)', numeric: true, cell: (p) => formatFixed(num(p.realized_pnl_gbp), 2, { signed: true }) },
                            { key: 'spread', header: 'Spread cost (GBP)', numeric: true, cell: (p) => formatFixed(num(p.spread_cost_gbp), 2) },
                            { key: 'slip', header: 'Slippage (GBP)', numeric: true, cell: (p) => formatFixed(num(p.slippage_cost_gbp), 2) },
                            { key: 'roll', header: 'Rollover P&L (GBP)', numeric: true, cell: (p) => formatFixed(num(p.rollover_pnl_gbp), 2, { signed: true }) },
                            { key: 'net', header: 'Net position (base units)', numeric: true, cell: (p) => `${formatFixed(num(p.net_position_base_units), 0, { signed: true })} ${str(p.units_currency) ?? ''}` },
                          ]}
                        />
                        {folds.length > 0 ? (
                          <Table<Row>
                            caption="Walk-forward folds (out of sample)"
                            dense
                            rows={folds}
                            rowKey={(f) => String(f.fold_index)}
                            columns={[
                              { key: 'n', header: 'Fold', rowHeader: true, cell: (f) => String(f.fold_index) },
                              { key: 'oos', header: 'Out-of-sample window', cell: (f) => `${formatLondon(str(f.oos_start_utc), { seconds: false })} → ${formatLondon(str(f.oos_end_utc), { seconds: false })}` },
                              { key: 'ret', header: 'Return', numeric: true, cell: (f) => formatPercentFraction(num(f.oos_return), 2, { signed: true }) },
                              { key: 'sh', header: 'Sharpe', numeric: true, cell: (f) => formatNumber(num(f.oos_sharpe), 2) },
                              { key: 'dd', header: 'Max drawdown', numeric: true, cell: (f) => formatPercentFraction(num(f.oos_max_dd), 2) },
                              { key: 'sp', header: 'Spread (GBP)', numeric: true, cell: (f) => formatFixed(num(f.oos_spread_gbp), 2) },
                              { key: 'ro', header: 'Rollover (GBP)', numeric: true, cell: (f) => formatFixed(num(f.oos_rollover_gbp), 2, { signed: true }) },
                              { key: 'tr', header: 'Trades', numeric: true, cell: (f) => formatInteger(num(f.oos_trades)) },
                            ]}
                          />
                        ) : null}
                      </Panel>
                      <Panel title="Cost model">
                        <DataTree value={r.cost_model} collapseFrom={1} />
                      </Panel>
                      <Panel title="Assumptions and limitations">
                        <NoteList title="Limitations" items={strings(r.limitations)} />
                        <NoteList title="Assumptions" items={strings(r.assumptions)} />
                      </Panel>
                    </>
                  );
                }}
              </RunGuard>
            </div>
          );
        }}
      </Async>
    </>
  );
}

// ================================================================ Commodities

export function CommoditiesDesk() {
  const state = useDesk('commodities');
  return (
    <>
      <PageHeader title="Commodities Desk" lede="Synthetic copper forward: mark, carry, margin and the forward curve." />
      <Notice tone="warn" title="Synthetic, LME-inspired model.">Not exchange-certified, not a tradable quote, and an analytics-only overlay (not in ledger NAV).</Notice>
      <Async state={state} label="metals analytics">
        {(desk) => (
          <RunGuard desk={desk} kind="metals_carry">
            {(run) => {
              const r = run.result;
              const contract = obj(r.contract);
              const fwd = obj(r.forward);
              const carry = obj(fwd.carry);
              const margin = obj(fwd.margin);
              const curve = obj(fwd.curve);
              const ccy = str(fwd.currency) ?? 'USD';
              const unit = str(contract.price_unit) ?? `${ccy} per tonne`;
              const warnings = strings(fwd.warnings);
              return (
                <div className="grid">
                  <Panel title="Forward position mark" wide>
                    <RunStamp run={run} extra={[
                      { label: 'Valuation', value: `${formatDate(str(fwd.valuation_date))} (as of ${formatLondon(str(fwd.as_of))})` },
                      { label: 'Units', value: `${unit}; amounts in ${ccy}` },
                      { label: 'Exchange certified', value: <BoolBadge value={contract.exchange_certified === true} yes="CERTIFIED" no="NOT CERTIFIED" noTone="warn" /> },
                    ]} />
                    <Notice tone="info" title="Dated fixture:">{str(r.source_note)}</Notice>
                    <MetricRow>
                      <Metric label="Forward mark" value={<span data-testid="forward-mark">{formatFixed(num(fwd.forward_mark), 2)}</span>} unit={unit} sub={`prompt ${formatDate(str(fwd.prompt_date))} (${str(fwd.tenor_bucket) ?? ''})`} />
                      <Metric label="Average entry" value={formatFixed(num(fwd.avg_entry_price), 2)} unit={unit} />
                      <Metric label="Position" value={`${formatInteger(num(fwd.net_lots))} lots`} sub={`${formatQuantity(num(fwd.net_tonnes))} tonnes`} />
                      <Metric label="Contract multiplier" value={formatQuantity(num(fwd.contract_multiplier))} unit="tonnes per lot" />
                      <Metric label="Notional" value={formatMoney(num(fwd.notional_usd), ccy)} />
                      <Metric label="Unrealised P&L" value={formatSignedMoney(num(fwd.unrealised_pnl_usd), ccy)} />
                    </MetricRow>
                    <p className="muted">{str(fwd.disclaimer)}</p>
                    {warnings.length > 0
                      ? <Notice tone="warn" role="alert" title="Engine warnings:"><ul className="tight">{warnings.map((w) => <li key={w}>{w}</li>)}</ul></Notice>
                      : <p className="muted"><span aria-hidden="true">✓ </span>Engine warnings: none.</p>}
                  </Panel>
                  <Panel title="Carry" note={`Sign: ${str(carry.sign) ?? 'negative = cost'}.`}>
                    <Kv rows={[
                      ['Carry period', `${formatInteger(num(carry.days))} day(s)`],
                      ['Financing', formatSignedMoney(num(carry.financing_usd), ccy)],
                      ['Warehouse rent', formatSignedMoney(num(carry.warehouse_rent_usd), ccy)],
                      ['Total carry', <span key="v" data-testid="carry-total">{formatSignedMoney(num(carry.total_usd), ccy)}</span>],
                      ['Financing rate', `${formatPercentFraction(num(obj(fwd.financing).annual_rate), 2)} a year, ACT/${formatInteger(num(obj(fwd.financing).day_count_basis))}`],
                      ['Warehouse rent rate', `${ccy} ${str(contract.warehouse_rent_per_tonne_day) ?? '?'} per tonne per day`],
                    ]} />
                  </Panel>
                  <Panel title="Margin" note={str(margin.model) ?? undefined}>
                    <Kv rows={[
                      ['Initial margin', formatMoney(num(margin.initial_margin_usd), ccy)],
                      ['Outright margin rate', formatPercentFraction(num(margin.outright_initial_margin_rate), 2)],
                      ['Margin utilisation', formatPercentFraction(num(margin.margin_utilisation), 2)],
                      ['Account equity (start)', formatMoney(num(margin.account_equity_start_usd), ccy)],
                      ['Net equity', formatMoney(num(margin.net_equity_usd), ccy)],
                      ['Cash balance', formatMoney(num(margin.cash_balance_usd), ccy)],
                      ['Cash reconciled', <BoolBadge key="v" value={margin.cash_reconciled === true} yes="RECONCILED" no="BREAK" />],
                    ]} />
                  </Panel>
                  <Panel title="Forward curve" note={`Regime: ${str(curve.regime) ?? 'n/a'}; slope ${str(curve.slope_bps_per_month) ?? '?'} bps a month.`}>
                    <BarList
                      title="Cash vs three-month price"
                      measure={unit}
                      data={[
                        { key: 'cash', label: `Cash (${formatDate(str(curve.cash_prompt_date))})`, value: toFloat(num(curve.cash_price)), display: formatFixed(num(curve.cash_price), 2) },
                        { key: '3m', label: `3M (${formatDate(str(curve.three_month_date))})`, value: toFloat(num(curve.three_month_price)), display: formatFixed(num(curve.three_month_price), 2) },
                      ]}
                    />
                    <Kv rows={[
                      ['Cash price', `${formatFixed(num(curve.cash_price), 2)} ${unit}`],
                      ['Three-month price', `${formatFixed(num(curve.three_month_price), 2)} ${unit}`],
                      ['Cash to 3M spread', `${formatFixed(num(curve.cash_to_3m_spread), 2, { signed: true })} ${unit}`],
                      ['Regime', <StatusBadge key="v" status={str(curve.regime)} tone="info" />],
                      ['Cash price source', str(curve.cash_price_source) ?? ''],
                    ]} />
                  </Panel>
                  <Panel title="Contract specification">
                    <Kv rows={[
                      ['Name', str(contract.name) ?? ''],
                      ['Symbol', <Mono key="v">{str(contract.symbol)}</Mono>],
                      ['Inspired by', str(contract.inspired_by) ?? ''],
                      ['Contract multiplier', `${formatQuantity(num(contract.contract_multiplier))} tonnes per lot`],
                      ['Price unit', unit],
                      ['Tick size', `${str(contract.tick_size) ?? '?'} ${unit}`],
                      ['Reference cash price', `${formatFixed(num(contract.reference_cash_price), 2)} ${unit}`],
                    ]} />
                    <details className="tree-details">
                      <summary>Fixture provenance</summary>
                      <DataTree value={contract.fixture} collapseFrom={2} />
                    </details>
                  </Panel>
                </div>
              );
            }}
          </RunGuard>
        )}
      </Async>
    </>
  );
}
