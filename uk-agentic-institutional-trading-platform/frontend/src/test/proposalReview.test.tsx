import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import type { ApprovalResult, ProposalView } from '../api/types';
import { formatLondon, formatMoney, formatPrice, formatQuantity } from '../lib/format';
import { ProposalReview } from '../modules/Compliance';
import approvalResult from './fixtures/approval.result.json';
import forbidden from './fixtures/error.forbidden.json';
import hashMismatch from './fixtures/error.hash-mismatch.json';
import awaiting from './fixtures/proposal.awaiting.json';
import workflow from './fixtures/workflow.awaiting.json';
import { baseRoutes, renderScreen } from './harness';
import { installFetchMock } from './mockFetch';

const proposal = awaiting as unknown as ProposalView;
const approved = approvalResult as unknown as ApprovalResult;
const id = proposal.proposal.proposal_id;
const path = '/compliance/proposals/:proposalId';
const at = `/compliance/proposals/${id}`;

function routes() {
  return [
    ...baseRoutes,
    { path: `/v1/proposals/${id}`, respond: { body: awaiting } },
    { path: `/v1/workflows/${proposal.workflow_id}`, respond: { body: workflow } },
  ];
}

describe('proposal review (a)', () => {
  it('shows the exact terms, the proposal hash and every policy finding', async () => {
    installFetchMock(routes());
    renderScreen(<ProposalReview />, { user: 'demo.approver', path, at });

    expect(await screen.findByTestId('proposal-hash')).toHaveTextContent(proposal.proposal_hash);
    expect(proposal.proposal_hash).toMatch(/^[0-9a-f]{64}$/);
    expect(screen.getByTestId('proposal-status')).toHaveTextContent('AWAITING_APPROVAL');

    const leg = proposal.proposal.legs[0]!;
    const legs = screen.getByRole('table', { name: /order legs \(exact terms\)/i });
    const row = within(legs).getByRole('row', { name: new RegExp(leg.leg_id) });
    expect(within(row).getByText(leg.instrument_id)).toBeInTheDocument();
    expect(within(row).getByText(leg.side)).toBeInTheDocument();
    expect(within(row).getByText(formatQuantity(leg.quantity))).toBeInTheDocument();
    expect(within(row).getByText(formatPrice(leg.limit_price, leg.quote_unit))).toBeInTheDocument();
    expect(formatPrice(leg.limit_price, leg.quote_unit)).toBe('10,420.00 GBX');
    expect(within(row).getByText(leg.settlement_currency)).toBeInTheDocument();

    expect(screen.getByTestId('terms-notional')).toHaveTextContent(formatMoney(proposal.proposal.estimated_notional_base, 'GBP'));
    expect(screen.getByText(formatMoney(proposal.proposal.estimated_costs_base, 'GBP'))).toBeInTheDocument();
    expect(screen.getAllByText(formatLondon(proposal.proposal.expires_at)).length).toBeGreaterThan(0);

    // every finding of every decision is listed, with observed vs limit
    for (const decision of proposal.policy_decisions) {
      const table = screen.getByRole('table', { name: new RegExp(decision.decision_id) });
      expect(within(table).getAllByRole('row')).toHaveLength(decision.findings.length + 1);
      for (const finding of decision.findings) {
        expect(within(table).getByText(finding.rule_id)).toBeInTheDocument();
      }
      const notional = decision.findings.find((f) => f.rule_id.endsWith('max_order_notional'))!;
      const notionalRow = within(table).getByRole('row', { name: new RegExp(notional.rule_id.replace(/[/.]/g, '\\$&')) });
      expect(within(notionalRow).getByText(notional.observed!)).toBeInTheDocument();
      expect(within(notionalRow).getByText(notional.limit!)).toBeInTheDocument();
      expect(within(notionalRow).getByText('PASS')).toBeInTheDocument();
    }

    // the compliance explanation is labelled advisory
    expect(await screen.findByText('ADVISORY ONLY')).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: /compliance explanation — advisory/i })).toBeInTheDocument();
  });

  it('sends exactly the displayed hash when the approver approves', async () => {
    const user = userEvent.setup();
    const mock = installFetchMock([
      ...routes(),
      { method: 'POST', path: `/v1/proposals/${id}/approvals`, respond: { status: 201, body: approvalResult } },
    ]);
    renderScreen(<ProposalReview />, { user: 'demo.approver', path, at });

    const displayedHash = (await screen.findByTestId('proposal-hash')).textContent;
    await user.type(screen.getByLabelText(/approval note/i), 'Reviewed exact terms');
    await user.click(screen.getByRole('button', { name: /approve exact terms/i }));

    const dialog = await screen.findByRole('alertdialog', { name: /confirm approval/i });
    expect(within(dialog).getByText(proposal.proposal_hash)).toBeInTheDocument();
    expect(mock.callsTo('POST', /approvals$/)).toHaveLength(0); // nothing is sent before confirmation
    await user.click(within(dialog).getByRole('button', { name: /approve this hash/i }));

    await waitFor(() => expect(mock.callsTo('POST', `/v1/proposals/${id}/approvals`)).toHaveLength(1));
    const call = mock.callsTo('POST', `/v1/proposals/${id}/approvals`)[0]!;
    expect(call.body).toEqual({ decision: 'APPROVE', proposal_hash: displayedHash, note: 'Reviewed exact terms' });
    expect(call.body).toMatchObject({ proposal_hash: proposal.proposal_hash });
    expect(call.headers.authorization).toBe('Bearer test-token-demo.approver');

    // the outcome is rendered from the API response
    expect(await screen.findByText(/decision recorded: approve/i)).toBeInTheDocument();
    expect(screen.getByText(approved.approval.approval_id)).toBeInTheDocument();
    expect(screen.getByRole('link', { name: approved.execution!.order_ids[0]! })).toHaveAttribute('href', `/trading?order=${approved.execution!.order_ids[0]}`);
    expect(screen.getByTestId('proposal-status')).toHaveTextContent(approved.proposal.status);
  });

  it('can reject, and sends the same hash with decision REJECT', async () => {
    const user = userEvent.setup();
    const rejected = { ...approvalResult, approval: { ...approvalResult.approval, decision: 'REJECT' }, execution: null, proposal: { ...approvalResult.proposal, status: 'REJECTED', orders: [] } };
    const mock = installFetchMock([...routes(), { method: 'POST', path: `/v1/proposals/${id}/approvals`, respond: { status: 201, body: rejected } }]);
    renderScreen(<ProposalReview />, { user: 'demo.approver', path, at });
    await user.click(await screen.findByRole('button', { name: /^reject/i }));
    await user.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: /reject this proposal/i }));
    await waitFor(() => expect(mock.callsTo('POST', /approvals$/)).toHaveLength(1));
    expect(mock.callsTo('POST', /approvals$/)[0]!.body).toEqual({ decision: 'REJECT', proposal_hash: proposal.proposal_hash, note: null });
  });

  it('hides the approval controls from a role without proposal:approve', async () => {
    installFetchMock(routes());
    renderScreen(<ProposalReview />, { user: 'demo.trader', path, at });
    expect(await screen.findByTestId('proposal-hash')).toHaveTextContent(proposal.proposal_hash);
    expect(screen.queryByRole('button', { name: /approve exact terms/i })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /^reject/i })).not.toBeInTheDocument();
    expect(screen.getByText(/approval controls hidden/i)).toBeInTheDocument();
  });

  it('renders a server refusal (hash mismatch 409, forbidden 403) without crashing', async () => {
    const user = userEvent.setup();
    const mock = installFetchMock([...routes(), { method: 'POST', path: `/v1/proposals/${id}/approvals`, respond: { status: hashMismatch.status, body: hashMismatch.json } }]);
    renderScreen(<ProposalReview />, { user: 'demo.approver', path, at });
    await user.click(await screen.findByRole('button', { name: /approve exact terms/i }));
    await user.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: /approve this hash/i }));
    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent(hashMismatch.json.error.code);
    expect(alert).toHaveTextContent(hashMismatch.json.error.details.reason_code);
    expect(alert).toHaveTextContent(hashMismatch.json.error.message);
    expect(screen.getByTestId('proposal-status')).toHaveTextContent('AWAITING_APPROVAL');

    mock.on({ method: 'POST', path: `/v1/proposals/${id}/approvals`, respond: { status: forbidden.status, body: forbidden.json } });
    await user.click(screen.getByRole('button', { name: /approve exact terms/i }));
    await user.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: /approve this hash/i }));
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('Refused by the server'));
    expect(screen.getByRole('alert')).toHaveTextContent(forbidden.json.error.message);
  });
});
