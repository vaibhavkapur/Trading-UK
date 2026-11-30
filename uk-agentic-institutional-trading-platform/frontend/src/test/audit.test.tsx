import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import type { AuditEventsResponse, AuditVerifyResponse } from '../api/types';
import { formatLondon } from '../lib/format';
import { AuditTrail } from '../modules/Audit';
import events from './fixtures/audit.events.json';
import verify from './fixtures/audit.verify.json';
import { baseRoutes, renderScreen } from './harness';
import { installFetchMock } from './mockFetch';

const payload = events as unknown as AuditEventsResponse;
const chain = verify as unknown as AuditVerifyResponse;

function routes() {
  return [
    ...baseRoutes,
    { path: '/v1/audit/verify', respond: { body: verify } },
    {
      path: '/v1/audit/events',
      respond: (call: { search: URLSearchParams }) => {
        const correlation = call.search.get('correlation_id');
        const items = correlation ? payload.items.filter((e) => e.correlation_id === correlation) : payload.items;
        return { body: { ...payload, items, next_after: items.at(-1)?.sequence ?? 0 } };
      },
    },
  ];
}

describe('audit inspection (e)', () => {
  it('renders every audit event and the hash-chain verification with its stated limits', async () => {
    installFetchMock(routes());
    renderScreen(<AuditTrail />, { user: 'demo.approver', at: '/audit' });

    const verification = await screen.findByTestId('chain-verification');
    expect(within(verification).getByTestId('chain-valid')).toHaveTextContent('VALID');
    expect(within(verification).getByTestId('chain-valid')).not.toHaveTextContent('INVALID');
    expect(within(verification).getByTestId('chain-records')).toHaveTextContent(String(chain.chain.records));
    expect(within(verification).getAllByText(chain.chain.head_hash!).length).toBeGreaterThan(0);
    expect(within(verification).getByText(chain.limits)).toBeInTheDocument();
    expect(chain.limits).toMatch(/tamper-evident, not tamper-proof/);

    const table = await screen.findByRole('table', { name: 'Audit events' });
    expect(within(table).getAllByRole('row')).toHaveLength(payload.items.length + 1);
    for (const event of [payload.items[0]!, payload.items.find((e) => e.action === 'proposal.approval')!, payload.items.at(-1)!]) {
      const row = within(table).getByRole('button', { name: `Open audit event ${event.sequence}` }).closest('tr')!;
      expect(row).toHaveTextContent(event.action);
      expect(row).toHaveTextContent(event.actor);
      expect(row).toHaveTextContent(event.object_id);
      expect(row).toHaveTextContent(event.outcome);
      expect(row).toHaveTextContent(formatLondon(event.timestamp, { millis: true }));
    }
    expect(screen.getByText(payload.scope)).toBeInTheDocument();
  });

  it('flags an invalid chain in words, not just colour', async () => {
    const mock = installFetchMock(routes());
    mock.on({ path: '/v1/audit/verify', respond: { body: { ...verify, chain: { ...verify.chain, valid: false, first_invalid_sequence: 7 } } } });
    renderScreen(<AuditTrail />, { user: 'demo.approver', at: '/audit' });
    expect(await screen.findByTestId('chain-valid')).toHaveTextContent('INVALID');
    expect(screen.getByText(/first invalid sequence/i)).toBeInTheDocument();
  });

  it('filters by correlation id through the API and opens an event with its hashes', async () => {
    const user = userEvent.setup();
    const mock = installFetchMock(routes());
    renderScreen(<AuditTrail />, { user: 'demo.approver', at: '/audit' });
    const approval = payload.items.find((e) => e.action === 'proposal.approval')!;
    const expected = payload.items.filter((e) => e.correlation_id === approval.correlation_id);

    await screen.findByRole('table', { name: 'Audit events' });
    await user.type(screen.getByLabelText('correlation id'), approval.correlation_id);
    await user.click(screen.getByRole('button', { name: /apply filters/i }));

    const filtered = await screen.findByRole('table', { name: 'Audit events (filtered)' });
    await waitFor(() => expect(within(filtered).getAllByRole('row')).toHaveLength(expected.length + 1));
    const last = mock.callsTo('GET', '/v1/audit/events').at(-1)!;
    expect(last.search.get('correlation_id')).toBe(approval.correlation_id);

    await user.click(within(filtered).getByRole('button', { name: `Open audit event ${approval.sequence}` }));
    const dialog = await screen.findByRole('dialog', { name: `Audit event #${approval.sequence}` });
    expect(within(dialog).getByText(approval.integrity_hash)).toBeInTheDocument();
    expect(within(dialog).getByText(approval.prev_hash)).toBeInTheDocument();
    expect(within(dialog).getByText(approval.payload_hash)).toBeInTheDocument();
  });
});
