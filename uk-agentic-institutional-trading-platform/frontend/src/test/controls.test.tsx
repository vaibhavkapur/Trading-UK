import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import type { ControlsResponse } from '../api/types';
import { formatLondon } from '../lib/format';
import { ComplianceCentre } from '../modules/Compliance';
import controls from './fixtures/controls.json';
import controlsKilled from './fixtures/controls.killed.json';
import forbidden from './fixtures/error.forbidden.json';
import killOn from './fixtures/kill.on.json';
import proposals from './fixtures/proposals.all.json';
import { baseRoutes, renderScreen } from './harness';
import { installFetchMock } from './mockFetch';

const routes = [
  ...baseRoutes,
  { path: '/v1/proposals', respond: { body: proposals } },
  { path: '/v1/controls', respond: { body: controls } },
];
const initial = controls as unknown as ControlsResponse;

describe('kill-switch control (d)', () => {
  it('is read-only for roles without control:kill_switch', async () => {
    const mock = installFetchMock(routes);
    for (const user of ['demo.trader', 'demo.approver', 'demo.researcher', 'demo.reviewer']) {
      const { unmount } = renderScreen(<ComplianceCentre />, { user, at: '/compliance' });
      expect(await screen.findByTestId('kill-state')).toHaveTextContent('INACTIVE');
      expect(screen.queryByLabelText(/reason \(required/i)).not.toBeInTheDocument();
      expect(screen.queryByRole('button', { name: /activate kill switch/i })).not.toBeInTheDocument();
      expect(screen.getByText(/only a risk administrator/i)).toBeInTheDocument();
      unmount();
    }
    expect(mock.callsTo('POST', '/v1/controls/kill-switch')).toHaveLength(0);
  });

  it('shows the state, reason, version and who changed it from the API', async () => {
    installFetchMock(routes);
    renderScreen(<ComplianceCentre />, { user: 'demo.riskadmin', at: '/compliance' });
    expect(await screen.findByTestId('kill-state')).toHaveTextContent('INACTIVE');
    expect(screen.getByText(initial.kill_switch.reason)).toBeInTheDocument();
    expect(screen.getAllByText(formatLondon(initial.kill_switch.updated_at)).length).toBeGreaterThan(0);
    expect(screen.getAllByText(initial.policy_version).length).toBeGreaterThan(0);
  });

  it('requires a reason and a confirmation before the risk administrator can activate it', async () => {
    const user = userEvent.setup();
    const mock = installFetchMock([...routes, { method: 'POST', path: '/v1/controls/kill-switch', respond: { body: killOn } }]);
    renderScreen(<ComplianceCentre />, { user: 'demo.riskadmin', at: '/compliance' });

    const button = await screen.findByRole('button', { name: /activate kill switch/i });
    const reason = screen.getByLabelText(/reason \(required/i);

    // no reason: blocked with a visible, announced error; nothing is sent
    await user.click(button);
    expect(await screen.findByText(/a reason of at least 3 characters is required/i)).toBeInTheDocument();
    expect(reason).toHaveAttribute('aria-invalid', 'true');
    expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument();

    // whitespace or too short is still not a reason
    await user.type(reason, '  a ');
    await user.click(button);
    expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument();
    expect(mock.callsTo('POST', '/v1/controls/kill-switch')).toHaveLength(0);

    await user.clear(reason);
    await user.type(reason, 'Capture drill');
    await user.click(button);
    const dialog = await screen.findByRole('alertdialog', { name: /activate the kill switch/i });
    expect(within(dialog).getByText('Capture drill')).toBeInTheDocument();
    expect(mock.callsTo('POST', '/v1/controls/kill-switch')).toHaveLength(0); // still nothing sent

    // cancelling sends nothing
    await user.click(within(dialog).getByRole('button', { name: 'Cancel' }));
    expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument();
    expect(mock.callsTo('POST', '/v1/controls/kill-switch')).toHaveLength(0);

    // confirm: exactly one POST with the typed reason; the view reloads the controls
    mock.on({ path: '/v1/controls', respond: { body: controlsKilled } });
    await user.click(button);
    await user.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: /confirm activate/i }));
    await waitFor(() => expect(mock.callsTo('POST', '/v1/controls/kill-switch')).toHaveLength(1));
    const call = mock.callsTo('POST', '/v1/controls/kill-switch')[0]!;
    expect(call.body).toEqual({ active: true, reason: 'Capture drill' });
    expect(call.headers.authorization).toBe('Bearer test-token-demo.riskadmin');

    await waitFor(() => expect(screen.getByTestId('kill-state')).toHaveTextContent('ACTIVE'));
    expect(screen.getByTestId('kill-state')).not.toHaveTextContent('INACTIVE');
    expect(screen.getByRole('button', { name: /resume \(deactivate kill switch\)/i })).toBeInTheDocument();
    await waitFor(() => expect(screen.getByTestId('announcer')).toHaveTextContent('Kill switch is now ACTIVE.'));
  });

  it('renders a server 403 as a refusal', async () => {
    const user = userEvent.setup();
    installFetchMock([...routes, { method: 'POST', path: '/v1/controls/kill-switch', respond: { status: forbidden.status, body: forbidden.json } }]);
    renderScreen(<ComplianceCentre />, { user: 'demo.riskadmin', at: '/compliance' });
    await user.type(await screen.findByLabelText(/reason \(required/i), 'drill');
    await user.click(screen.getByRole('button', { name: /activate kill switch/i }));
    await user.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: /confirm activate/i }));
    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent('Refused by the server');
    expect(alert).toHaveTextContent(forbidden.json.error.code);
    expect(screen.getByTestId('kill-state')).toHaveTextContent('INACTIVE');
  });
});

describe('approval queue', () => {
  it('lists only proposals awaiting approval, with links to the review screen', async () => {
    installFetchMock(routes);
    renderScreen(<ComplianceCentre />, { user: 'demo.approver', at: '/compliance' });
    const awaiting = proposals.items.filter((p) => p.status === 'AWAITING_APPROVAL');
    const queue = await screen.findByRole('table', { name: `Awaiting approval (${awaiting.length})` });
    expect(within(queue).getAllByRole('row')).toHaveLength(awaiting.length + 1);
    for (const p of awaiting) {
      expect(within(queue).getByRole('link', { name: p.proposal_id })).toHaveAttribute('href', `/compliance/proposals/${p.proposal_id}`);
    }
    const all = screen.getByRole('table', { name: 'All proposals' });
    expect(within(all).getAllByRole('row')).toHaveLength(proposals.items.length + 1);
    expect(within(all).getAllByText('POLICY_REJECTED').length).toBe(proposals.items.filter((p) => p.status === 'POLICY_REJECTED').length);
  });
});
