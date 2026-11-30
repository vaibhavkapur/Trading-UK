import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import type { OrderDetail, OrderListItem, Page, ProposalView } from '../api/types';
import { formatLondonTime, formatMoney, formatPrice, formatQuantity } from '../lib/format';
import { OrderDetailView, TradingTerminal } from '../modules/TradingTerminal';
import orderDetail from './fixtures/order.detail.json';
import orders from './fixtures/orders.json';
import portfolios from './fixtures/portfolios.json';
import killed from './fixtures/proposal.killed.json';
import rejected from './fixtures/proposal.rejected.json';
import snapshot from './fixtures/snapshot.json';
import { baseRoutes, renderScreen } from './harness';
import { installFetchMock } from './mockFetch';

const detail = orderDetail as unknown as OrderDetail;
const page = orders as unknown as Page<OrderListItem>;
const order = page.items[0]!;
const partialReport = detail.execution_reports.find((r) => r.exec_type === 'PARTIAL_FILL')!;
const fillReport = detail.execution_reports.find((r) => r.exec_type === 'FILL')!;

function tradingRoutes() {
  return [
    ...baseRoutes,
    { path: '/v1/orders', respond: { body: orders } },
    { path: `/v1/orders/${order.order_id}`, respond: { body: orderDetail } },
    { path: '/v1/portfolios', respond: { body: portfolios } },
    { path: '/v1/market/snapshots/current', respond: { body: snapshot } },
    { path: '/v1/audit/events', respond: { body: { items: [], next_after: 0, limit: 100, scope: 'test' } } },
  ];
}

describe('paper fills in the blotter and order detail (b)', () => {
  it('shows a partial fill, then the filled order, as the blotter refreshes', async () => {
    const user = userEvent.setup();
    // First poll: the order as it stood after execution report 2 (PARTIAL_FILL) of the captured payload.
    const partial = {
      ...orders,
      items: [{ ...order, status: 'PARTIALLY_FILLED', filled_quantity: partialReport.cumulative_quantity, remaining_quantity: partialReport.leaves_quantity, fills: 1, reconciled: false }],
    };
    const mock = installFetchMock(tradingRoutes());
    mock.on({ path: '/v1/orders', respond: { body: partial } });
    renderScreen(<TradingTerminal />, { user: 'demo.trader', at: '/trading' });

    const blotter = await screen.findByRole('table', { name: /paper orders \(1\)/i });
    let row = within(blotter).getByRole('row', { name: new RegExp(order.order_id) });
    expect(within(row).getByText('PARTIALLY_FILLED')).toBeInTheDocument();
    expect(within(row).getByText(formatQuantity(partialReport.cumulative_quantity))).toBeInTheDocument(); // 480 filled
    expect(within(row).getByText(formatQuantity(partialReport.leaves_quantity))).toBeInTheDocument(); // 720 remaining
    expect(within(row).getByText(formatPrice(order.limit_price, order.quote_unit))).toBeInTheDocument();

    // Next refresh: the real captured payload, fully filled.
    mock.on({ path: '/v1/orders', respond: { body: orders } });
    await user.click(screen.getByRole('button', { name: /refresh now/i }));
    await waitFor(() => {
      row = within(screen.getByRole('table', { name: /paper orders \(1\)/i })).getByRole('row', { name: new RegExp(order.order_id) });
      expect(within(row).getByText('FILLED')).toBeInTheDocument();
    });
    expect(within(row).queryByText('PARTIALLY_FILLED')).not.toBeInTheDocument();
    expect(within(row).getAllByText(formatQuantity(order.filled_quantity)).length).toBeGreaterThan(0);
    expect(within(row).getByText('RECONCILED')).toBeInTheDocument();
  });

  it('opens the order drawer with lifecycle, fills, remaining quantity, reservations and route plan', async () => {
    const user = userEvent.setup();
    installFetchMock(tradingRoutes());
    renderScreen(<TradingTerminal />, { user: 'demo.trader', at: '/trading' });
    await user.click(await screen.findByRole('button', { name: `Open order ${order.order_id}` }));

    const drawer = await screen.findByRole('dialog', { name: new RegExp(order.order_id) });
    expect(await within(drawer).findByTestId('order-status')).toHaveTextContent(detail.order.status);

    // lifecycle: NEW -> PARTIAL_FILL -> FILL, in sequence order, with cumulative and leaves quantities
    const lifecycle = within(drawer).getByRole('table', { name: /execution reports/i });
    const rows = within(lifecycle).getAllByRole('row').slice(1);
    expect(rows.map((r) => within(r).getByRole('rowheader').textContent)).toEqual(detail.execution_reports.map((r) => expect.stringContaining(r.exec_type)));
    expect(detail.execution_reports.map((r) => r.exec_type)).toEqual(['NEW', 'PARTIAL_FILL', 'FILL']);
    const partialRow = rows[1]!;
    expect(within(partialRow).getAllByText(formatQuantity(partialReport.last_quantity)).length).toBe(2); // last qty and cumulative are both 480
    expect(within(partialRow).getByText(formatQuantity(partialReport.leaves_quantity))).toBeInTheDocument();
    expect(within(partialRow).getByText(formatMoney(partialReport.fee_amount, partialReport.fee_currency))).toBeInTheDocument();
    expect(within(partialRow).getByText(formatLondonTime(partialReport.executed_at, { millis: true }))).toBeInTheDocument();
    const fillRow = rows[2]!;
    expect(within(fillRow).getByText(formatQuantity(fillReport.cumulative_quantity))).toBeInTheDocument(); // 1,200 cumulative
    expect(within(fillRow).getByText(formatQuantity(fillReport.leaves_quantity))).toBeInTheDocument(); // 0 leaves

    // fills
    const fills = within(drawer).getByRole('table', { name: /^fills$/i });
    expect(within(fills).getAllByRole('row')).toHaveLength(detail.fills.length + 1);
    for (const fill of detail.fills) {
      const fillRowEl = within(fills).getByRole('row', { name: new RegExp(fill.fill_id) });
      expect(within(fillRowEl).getByText(formatQuantity(fill.quantity))).toBeInTheDocument();
      expect(within(fillRowEl).getByText(formatPrice(fill.price, fill.quote_unit))).toBeInTheDocument();
      expect(within(fillRowEl).getByText(formatMoney(fill.gross_amount, fill.settlement_currency))).toBeInTheDocument();
    }

    expect(within(drawer).getByTestId('filled-quantity')).toHaveTextContent(formatQuantity(detail.order.filled_quantity));
    expect(within(drawer).getByTestId('remaining-quantity')).toHaveTextContent(formatQuantity(detail.remaining_quantity));

    const reservations = within(drawer).getByRole('table', { name: /reservations/i });
    for (const r of detail.reservations) {
      const reservationRow = within(reservations).getByRole('row', { name: new RegExp(r.bucket) });
      expect(within(reservationRow).getByText(r.status)).toBeInTheDocument();
      expect(within(reservationRow).getByText(formatMoney(r.consumed, 'GBP'))).toBeInTheDocument();
    }
    expect(within(drawer).getByRole('table', { name: /route candidates/i })).toBeInTheDocument();
    expect(within(drawer).getByRole('link', { name: detail.tca_report_id! })).toBeInTheDocument();
  });

  it('gates cancel and reconcile by role', () => {
    installFetchMock(baseRoutes);
    const working: OrderDetail = { ...detail, order: { ...detail.order, status: 'SUBMITTED', filled_quantity: '0' }, remaining_quantity: detail.order.quantity };
    const { unmount } = renderScreen(<OrderDetailView detail={working} />, { user: 'demo.trader' });
    expect(screen.getByRole('button', { name: /cancel order/i })).toBeEnabled();
    expect(screen.queryByRole('button', { name: /reconcile/i })).not.toBeInTheDocument();
    unmount();

    renderScreen(<OrderDetailView detail={working} />, { user: 'demo.riskadmin' });
    expect(screen.getByRole('button', { name: /cancel order/i })).toBeEnabled();
    expect(screen.getByRole('button', { name: /reconcile with simulated broker/i })).toBeEnabled();
  });

  it('gives an approver a read-only order view and disables cancel on a filled order', () => {
    installFetchMock(baseRoutes);
    const { unmount } = renderScreen(<OrderDetailView detail={detail} />, { user: 'demo.approver' });
    expect(screen.queryByRole('button', { name: /cancel order/i })).not.toBeInTheDocument();
    expect(screen.getByText(/can view orders only/i)).toBeInTheDocument();
    unmount();
    renderScreen(<OrderDetailView detail={detail} />, { user: 'demo.trader' });
    expect(screen.getByRole('button', { name: /cancel order/i })).toBeDisabled();
  });
});

describe('policy-rejected proposal from the ticket (c)', () => {
  const view = rejected as unknown as ProposalView;
  const failing = view.policy_decisions.flatMap((d) => d.findings.filter((f) => !f.passed));

  it('creates a proposal (not an order) and shows the failing reason codes', async () => {
    const user = userEvent.setup();
    const mock = installFetchMock([
      ...tradingRoutes(),
      { method: 'POST', path: '/v1/portfolios/PF-DEMO-001/rebalance-proposals', respond: { status: 201, body: rejected } },
    ]);
    renderScreen(<TradingTerminal />, { user: 'demo.trader', at: '/trading' });

    const ticket = await screen.findByRole('form', { name: /manual order ticket/i });
    expect(screen.getByText(/does not place an order/i)).toBeInTheDocument();
    await waitFor(() => expect(within(ticket).getByRole('option', { name: /EQ\.AZN\.XLON/ })).toBeInTheDocument());
    await user.selectOptions(within(ticket).getByLabelText('Instrument'), 'EQ.AZN.XLON');
    await user.type(within(ticket).getByLabelText(/quantity/i), '9000');
    expect(within(ticket).getByLabelText(/limit price in GBX \(pence\)/i)).toBeInTheDocument();
    await user.click(within(ticket).getByRole('button', { name: /create proposal for approval/i }));

    await waitFor(() => expect(mock.callsTo('POST', /rebalance-proposals$/)).toHaveLength(1));
    const call = mock.callsTo('POST', /rebalance-proposals$/)[0]!;
    expect(call.body).toEqual({ trades: [{ instrument_id: 'EQ.AZN.XLON', side: 'BUY', quantity: '9000', order_type: 'LIMIT' }], rationale: '' });
    expect(call.headers['idempotency-key']).toBeTruthy();

    const result = await screen.findByTestId('ticket-result');
    expect(within(result).getByTestId('ticket-status')).toHaveTextContent('POLICY_REJECTED');
    expect(view.status).toBe('POLICY_REJECTED');
    expect(failing.map((f) => f.reason_code).sort()).toEqual(['CONCENTRATION_LIMIT_EXCEEDED', 'ORDER_NOTIONAL_LIMIT_EXCEEDED']);
    for (const finding of failing) {
      const item = within(result).getByText(finding.reason_code).closest('li')!;
      expect(item).toHaveTextContent(finding.message);
      expect(item).toHaveTextContent(`observed ${finding.observed}`);
      expect(item).toHaveTextContent(`limit ${finding.limit}`);
    }
    expect(within(result).getByText(formatMoney(view.proposal.estimated_notional_base, 'GBP'))).toBeInTheDocument();
    expect(within(result).getByText(/rejected by the policy gate/i)).toBeInTheDocument();
  });

  it('validates the ticket before sending anything', async () => {
    const user = userEvent.setup();
    const mock = installFetchMock(tradingRoutes());
    renderScreen(<TradingTerminal />, { user: 'demo.trader', at: '/trading' });
    const ticket = await screen.findByRole('form', { name: /manual order ticket/i });
    await user.click(within(ticket).getByRole('button', { name: /create proposal for approval/i }));
    expect(within(ticket).getByText(/choose an instrument/i)).toBeInTheDocument();
    expect(within(ticket).getByText(/enter a positive number/i)).toBeInTheDocument();
    expect(mock.callsTo('POST', /rebalance-proposals$/)).toHaveLength(0);
  });

  it('disables the ticket for a role that cannot create proposals', async () => {
    installFetchMock(tradingRoutes());
    renderScreen(<TradingTerminal />, { user: 'demo.approver', at: '/trading' });
    const ticket = await screen.findByRole('form', { name: /manual order ticket/i });
    expect(screen.getByText(/ticket disabled/i)).toBeInTheDocument();
    expect(within(ticket).getByRole('button', { name: /create proposal for approval/i })).toBeDisabled();
  });

  it('shows KILL_SWITCH_ACTIVE when the kill switch rejected the proposal', async () => {
    const user = userEvent.setup();
    installFetchMock([
      ...tradingRoutes(),
      { method: 'POST', path: '/v1/portfolios/PF-DEMO-001/rebalance-proposals', respond: { status: 201, body: killed } },
    ]);
    renderScreen(<TradingTerminal />, { user: 'demo.trader', at: '/trading' });
    const ticket = await screen.findByRole('form', { name: /manual order ticket/i });
    await waitFor(() => expect(within(ticket).getByRole('option', { name: /EQ\.VOD\.XLON/ })).toBeInTheDocument());
    await user.selectOptions(within(ticket).getByLabelText('Instrument'), 'EQ.VOD.XLON');
    await user.type(within(ticket).getByLabelText(/quantity/i), '100');
    await user.click(within(ticket).getByRole('button', { name: /create proposal for approval/i }));
    const result = await screen.findByTestId('ticket-result');
    expect(within(result).getByTestId('ticket-status')).toHaveTextContent('POLICY_REJECTED');
    expect(within(result).getByText('KILL_SWITCH_ACTIVE')).toBeInTheDocument();
  });
});
