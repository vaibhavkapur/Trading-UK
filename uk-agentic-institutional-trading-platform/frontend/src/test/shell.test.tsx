import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import { describe, expect, it } from 'vitest';
import { App } from '../App';
import type { Health, MarketSnapshot } from '../api/types';
import { SessionProvider } from '../auth/SessionContext';
import { formatLondon } from '../lib/format';
import { MODULES, SIMULATION_LABEL } from '../modules/registry';
import health from './fixtures/health.json';
import healthKilled from './fixtures/health.killed.json';
import identities from './fixtures/identities.json';
import snapshot from './fixtures/snapshot.json';
import { baseRoutes, sessionFor } from './harness';
import { installFetchMock } from './mockFetch';

function renderApp(user: string | null, at = '/market') {
  return render(
    <MemoryRouter initialEntries={[at]} future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
      <SessionProvider initialSession={user ? sessionFor(user) : null}>
        <App />
      </SessionProvider>
    </MemoryRouter>,
  );
}

const marketRoutes = [
  ...baseRoutes,
  { path: '/v1/market/snapshots/current', respond: { body: snapshot } },
  { path: '/v1/market/instruments', respond: { body: { items: [] } } },
  { path: '/v1/desks/market', respond: { pending: true } },
];

describe('persistent shell', () => {
  it('shows the offline-simulation indicator, the fourteen modules, the scenario clock, kill switch and health', async () => {
    installFetchMock(marketRoutes);
    renderApp('demo.trader');
    const h = health as unknown as Health;

    expect(screen.getByTestId('simulation-flag')).toHaveTextContent(SIMULATION_LABEL);
    expect(SIMULATION_LABEL).toBe('OFFLINE SIMULATION — synthetic data');
    const nav = screen.getByRole('navigation', { name: 'Modules' });
    expect(MODULES).toHaveLength(14);
    for (const module of MODULES) expect(within(nav).getByRole('link', { name: new RegExp(module.label) })).toHaveAttribute('href', module.path);
    expect(within(nav).getByRole('link', { name: /audit trail/i })).toBeInTheDocument();
    expect(within(nav).getByRole('link', { name: /market overview/i })).toHaveAttribute('aria-current', 'page');

    expect(screen.getByRole('banner')).toBeInTheDocument();
    expect(screen.getByRole('main')).toBeInTheDocument();
    expect(screen.getByRole('contentinfo')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: /skip to main content/i })).toHaveAttribute('href', '#main');

    expect(await screen.findByTestId('scenario-clock')).toHaveTextContent(formatLondon(h.scenario_clock));
    expect(screen.getByTestId('scenario-clock')).toHaveTextContent('30 Nov 2026 09:30:00 GMT');
    expect(screen.getByTestId('kill-switch-status')).toHaveTextContent('INACTIVE');
    expect(screen.getByText(h.notice)).toBeInTheDocument();
    expect(screen.getByTestId('identity-name')).toHaveTextContent('Demo Trader (proposer)');

    // the market module renders real snapshot data with units and freshness
    const snap = snapshot as unknown as MarketSnapshot;
    const quotes = await screen.findByRole('table', { name: 'Snapshot quotes' });
    expect(within(quotes).getAllByRole('row')).toHaveLength(snap.quotes.length + 1);
    const azn = within(quotes).getByRole('row', { name: /EQ\.AZN\.XLON/ });
    expect(azn).toHaveTextContent('10,410.00');
    expect(azn).toHaveTextContent('GBX (pence) → GBP');
    expect(azn).toHaveTextContent('FRESH');
    expect(azn).toHaveTextContent('EXECUTABLE');
    // INDICATIVE appears once for the executable flag and once for the API quality label of the same quote
    expect(within(quotes).getAllByText('INDICATIVE').length).toBe(snap.quotes.filter((q) => !q.executable).length + snap.quotes.filter((q) => q.quality === 'INDICATIVE').length);
    expect(within(quotes).getAllByText('EXECUTABLE').length).toBe(snap.quotes.filter((q) => q.executable).length);
    expect(screen.getByText('1 GBP = 1.2650 USD')).toBeInTheDocument();
    expect(screen.getByText(snap.as_of_london)).toBeInTheDocument();
  });

  it('shows an active kill switch in the top bar in words', async () => {
    installFetchMock([...marketRoutes, { path: '/v1/health', respond: { body: healthKilled } }]);
    renderApp('demo.trader');
    const status = await screen.findByTestId('kill-switch-status');
    expect(status).toHaveTextContent('ACTIVE — submissions blocked');
    expect(screen.getByText('degraded')).toBeInTheDocument();
  });

  it('reports an unreachable backend', async () => {
    installFetchMock([...marketRoutes, { path: '/v1/health', respond: () => { throw new TypeError('Failed to fetch'); } }]);
    renderApp('demo.trader');
    expect(await screen.findByText('UNREACHABLE')).toBeInTheDocument();
    expect(screen.getByTestId('simulation-flag')).toBeInTheDocument();
  });
});

describe('dev sign-in', () => {
  it('lists the demo identities, keeps the simulation indicator, and disables the agent identity', async () => {
    const user = userEvent.setup();
    const mock = installFetchMock([
      ...marketRoutes,
      { method: 'POST', path: '/v1/dev/session', respond: (call) => ({ body: sessionFor((call.body as { user_id: string }).user_id) }) },
    ]);
    renderApp(null);
    expect(screen.getByTestId('simulation-flag')).toHaveTextContent(SIMULATION_LABEL);
    expect(await screen.findByRole('button', { name: /demo trader \(proposer\)/i })).toBeEnabled();
    expect(screen.getAllByRole('listitem')).toHaveLength(identities.identities.length);

    const agent = screen.getByRole('button', { name: /ai copilot/i });
    expect(agent).toBeDisabled();
    expect(agent).toHaveAccessibleDescription(/sign-in disabled/i);

    await user.click(screen.getByRole('button', { name: /demo approver demo\.approver ·/i }));
    expect(mock.callsTo('POST', '/v1/dev/session')[0]!.body).toEqual({ user_id: 'demo.approver' });
    expect(await screen.findByTestId('identity-name')).toHaveTextContent('Demo Approver');

    // the switcher offers the same identities and keeps the agent disabled
    const switcher = screen.getByLabelText('Switch demo identity');
    expect(within(switcher).getByRole('option', { name: /agent\.copilot/ })).toBeDisabled();
    await user.selectOptions(switcher, 'demo.riskadmin');
    expect(await screen.findByText('Demo Risk Administrator')).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Sign out' }));
    expect(await screen.findByRole('heading', { name: /sign in with a demo identity/i })).toBeInTheDocument();
  });
});
