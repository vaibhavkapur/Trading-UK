import { screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import type { ApprovalResult, OrderListItem, Page, PortfolioView, RiskResponse, TcaReport } from '../api/types';
import { formatBps, formatLondon, formatMoney, formatPercentFraction, formatPercentValue, formatPrice, formatQuantity, formatSignedMoney } from '../lib/format';
import { ProposalReview } from '../modules/Compliance';
import { ExecutionAnalytics } from '../modules/ExecutionAnalytics';
import { PortfolioManager } from '../modules/Portfolio';
import { RiskDashboard } from '../modules/RiskDashboard';
import { TradingTerminal } from '../modules/TradingTerminal';
import approvalResult from './fixtures/approval.result.json';
import orders from './fixtures/orders.json';
import portfolio from './fixtures/portfolio.after.json';
import portfolios from './fixtures/portfolios.json';
import risk from './fixtures/risk.after.json';
import snapshot from './fixtures/snapshot.json';
import tcaList from './fixtures/tca.list.json';
import workflow from './fixtures/workflow.awaiting.json';
import { baseRoutes, renderScreen } from './harness';
import { installFetchMock } from './mockFetch';

/**
 * UI / API consistency (f): what is on screen must be the API payload value, formatted by the one
 * shared formatter and nothing else. The literal strings pin the formatter to the captured values.
 */
describe('UI/API consistency (f)', () => {
  it('NAV, cash and positions equal the portfolio payload', async () => {
    const view = portfolio as unknown as PortfolioView;
    installFetchMock([
      ...baseRoutes,
      { path: '/v1/portfolios', respond: { body: portfolios } },
      { path: '/v1/portfolios/PF-DEMO-001', respond: { body: portfolio } },
      { path: '/v1/workflows', respond: { body: { items: [], total: 0, limit: 50, offset: 0 } } },
    ]);
    renderScreen(<PortfolioManager />, { user: 'demo.trader', at: '/portfolio' });

    expect(await screen.findByTestId('nav')).toHaveTextContent(formatMoney(view.snapshot.nav_base, 'GBP'));
    expect(view.snapshot.nav_base).toBe('9999288.68');
    expect(screen.getByTestId('nav')).toHaveTextContent('GBP 9,999,288.68');
    expect(screen.getByText(view.as_of_london)).toBeInTheDocument();

    const positions = screen.getByRole('table', { name: /^positions/i });
    for (const p of view.snapshot.positions) {
      const row = within(positions).getByRole('row', { name: new RegExp(p.instrument_id.replace(/\./g, '\\.')) });
      expect(within(row).getByText(formatQuantity(p.quantity))).toBeInTheDocument();
      expect(within(row).getByText(formatPrice(p.market_price, p.quote_unit))).toBeInTheDocument();
      expect(within(row).getByText(formatMoney(p.market_value_base, 'GBP'))).toBeInTheDocument();
      expect(within(row).getByText(formatPercentValue(p.weight_pct, 2))).toBeInTheDocument();
      expect(within(row).getByText(formatSignedMoney(p.unrealised_pnl_base, 'GBP'))).toBeInTheDocument();
    }
    // GBX-quoted line: price in pence, value in pounds, both labelled
    const azn = view.snapshot.positions.find((p) => p.instrument_id === 'EQ.AZN.XLON')!;
    const aznRow = within(positions).getByRole('row', { name: /EQ\.AZN\.XLON/ });
    expect(azn.quote_unit).toBe('GBX');
    expect(within(aznRow).getByText('10,412.00 GBX')).toBeInTheDocument();
    expect(within(aznRow).getByText('GBP 1,582,624.00')).toBeInTheDocument();
    expect(within(aznRow).getByText('GBP +57,656.00')).toBeInTheDocument();

    const cash = screen.getByRole('table', { name: /cash by currency/i });
    for (const c of view.snapshot.cash) {
      const row = within(cash).getByRole('row', { name: new RegExp(`^${c.currency}`) });
      expect(within(row).getAllByText(formatMoney(c.amount, c.currency)).length).toBeGreaterThan(0);
      expect(within(row).getAllByText(formatMoney(c.amount_base, 'GBP')).length).toBeGreaterThan(0);
    }
    expect(screen.getByText('BALANCED')).toBeInTheDocument();
    expect(screen.getByText(/analytics only, not in ledger NAV/i)).toBeInTheDocument();
  });

  it('the order status and quantities in the blotter equal the orders payload', async () => {
    const page = orders as unknown as Page<OrderListItem>;
    installFetchMock([
      ...baseRoutes,
      { path: '/v1/orders', respond: { body: orders } },
      { path: '/v1/portfolios', respond: { body: portfolios } },
      { path: '/v1/market/snapshots/current', respond: { body: snapshot } },
    ]);
    renderScreen(<TradingTerminal />, { user: 'demo.trader', at: '/trading' });
    const blotter = await screen.findByRole('table', { name: `Paper orders (${page.items.length})` });
    for (const o of page.items) {
      const row = within(blotter).getByRole('row', { name: new RegExp(o.order_id) });
      expect(within(row).getByText(o.status)).toBeInTheDocument();
      expect(within(row).getByText(o.side)).toBeInTheDocument();
      expect(within(row).getByText(formatQuantity(o.remaining_quantity))).toBeInTheDocument();
      expect(within(row).getByText(formatPrice(o.limit_price, o.quote_unit))).toBeInTheDocument();
      expect(within(row).getByText(formatLondon(o.created_at))).toBeInTheDocument();
      expect(within(row).getByText(`${o.broker_id} / ${o.venue_id}`)).toBeInTheDocument();
    }
    expect(page.items[0]!.status).toBe('FILLED');
  });

  it('approval details equal the approval payload', async () => {
    const result = approvalResult as unknown as ApprovalResult;
    const view = result.proposal;
    const approval = view.approval!;
    installFetchMock([
      ...baseRoutes,
      { path: `/v1/proposals/${view.proposal.proposal_id}`, respond: { body: view } },
      { path: `/v1/workflows/${view.workflow_id}`, respond: { body: workflow } },
    ]);
    renderScreen(<ProposalReview />, { user: 'demo.approver', path: '/compliance/proposals/:proposalId', at: `/compliance/proposals/${view.proposal.proposal_id}` });

    expect(await screen.findByTestId('proposal-status')).toHaveTextContent(view.status);
    expect(screen.getByTestId('proposal-hash')).toHaveTextContent(view.proposal_hash);
    expect(approval.proposal_hash).toBe(view.proposal_hash);
    const decision = screen.getByRole('region', { name: 'Decision' });
    expect(within(decision).getByText(approval.decision)).toBeInTheDocument();
    expect(within(decision).getByText(approval.approver_id)).toBeInTheDocument();
    expect(within(decision).getByText(approval.approval_id)).toBeInTheDocument();
    expect(within(decision).getByText(approval.proposal_hash)).toBeInTheDocument();
    expect(within(decision).getByText(approval.note!)).toBeInTheDocument();
    expect(within(decision).getByText(formatLondon(approval.decided_at))).toBeInTheDocument();
    // an already-decided proposal offers no decision controls
    expect(screen.queryByRole('button', { name: /approve exact terms/i })).not.toBeInTheDocument();
    expect(within(decision).getByRole('link', { name: view.orders[0]!.order_id })).toBeInTheDocument();
  });

  it('VaR, concentration and coverage equal the risk payload', async () => {
    const data = risk as unknown as RiskResponse;
    const mock = installFetchMock([
      ...baseRoutes,
      { path: '/v1/portfolios', respond: { body: portfolios } },
      { path: '/v1/risk/reports/current', respond: { body: risk } },
    ]);
    renderScreen(<RiskDashboard />, { user: 'demo.riskadmin', at: '/risk' });

    expect(await screen.findByTestId('var')).toHaveTextContent(formatMoney(data.report.var_base, 'GBP'));
    expect(data.report.var_base).toBe('196261.11');
    expect(screen.getByTestId('var')).toHaveTextContent('GBP 196,261.11');
    expect(screen.getByText(`VaR ${formatPercentFraction(data.report.confidence, 0)} / ${data.report.horizon_days}-day`)).toBeInTheDocument();
    expect(screen.getByTestId('max-single-name')).toHaveTextContent(formatPercentFraction(data.report.concentration.max_single_name_pct_nav, 2));
    expect(screen.getByTestId('coverage')).toHaveTextContent(formatPercentFraction(data.report.exposures.coverage.covered_gross_pct, 2));
    expect(mock.callsTo('GET', '/v1/risk/reports/current')[0]!.search.get('portfolio_id')).toBe('PF-DEMO-001');

    const stress = screen.getByRole('table', { name: /stress scenarios \(table view\)/i });
    expect(within(stress).getAllByRole('row')).toHaveLength(data.report.scenarios.length + 1);
    const concentration = screen.getByRole('table', { name: /single-name concentration/i });
    for (const s of data.report.concentration.single_name) {
      const row = within(concentration).getByRole('row', { name: new RegExp(s.instrument_id.replace(/\./g, '\\.')) });
      expect(within(row).getByText(formatPercentFraction(s.pct_nav, 2))).toBeInTheDocument();
      expect(within(row).getByText('WITHIN LIMIT')).toBeInTheDocument();
    }
    expect(screen.getByText(`policy limit ${String(data.limits.portfolio_limits.max_single_name_weight_pct)}% of NAV`)).toBeInTheDocument();
  });

  it('TCA figures equal the TCA payload, with units and the sign convention', async () => {
    const report = (tcaList as unknown as { items: TcaReport[] }).items[0]!;
    installFetchMock([
      ...baseRoutes,
      { path: '/v1/tca/reports', respond: { body: tcaList } },
      { path: '/v1/market/instruments', respond: { body: { items: [] } } },
    ]);
    renderScreen(<ExecutionAnalytics />, { user: 'demo.trader', at: '/execution' });
    const view = await screen.findByTestId('tca-report');
    expect(within(view).getByTestId('tca-arrival')).toHaveTextContent(formatPrice(report.arrival_price, report.quote_unit));
    expect(within(view).getByTestId('tca-avg-fill')).toHaveTextContent(formatPrice(report.average_fill_price, report.quote_unit));
    expect(within(view).getByTestId('tca-shortfall')).toHaveTextContent(formatBps(report.implementation_shortfall_bps, 4));
    expect(within(view).getByTestId('tca-total-cost')).toHaveTextContent(formatMoney(report.total_cost_base, 'GBP'));
    expect(within(view).getByTestId('tca-arrival')).toHaveTextContent('10,412.00 GBX');
    expect(within(view).getByTestId('tca-total-cost')).toHaveTextContent('GBP 711.32');
    expect(within(view).getByText(report.sign_convention)).toBeInTheDocument();
    for (const limitation of report.limitations) expect(within(view).getByText(limitation)).toBeInTheDocument();
  });
});
