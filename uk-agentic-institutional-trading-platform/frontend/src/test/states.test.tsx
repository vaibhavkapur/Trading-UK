import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import { CASE_DISCLAIMER, MarketSurveillance } from '../modules/Surveillance';
import forbidden from './fixtures/error.forbidden.json';
import empty from './fixtures/surveillance.empty.json';
import { baseRoutes, renderScreen } from './harness';
import { installFetchMock } from './mockFetch';

/** A case in the shape of contracts/schemas/SurveillanceCase.schema.json (the capture DB had none). */
const sampleCase = {
  case_id: 'case-test-0001', rule_id: 'RULE-TEST-01', rule_version: '1.0.0', indicator: 'test indicator', status: 'OPEN',
  event_refs: ['ord-1:placed', 'ord-1:1'], evidence_hash: 'ab'.repeat(32), created_at: '2026-11-30T09:31:00Z', updated_at: '2026-11-30T09:31:00Z',
  disclaimer: 'Review flag only; not a finding of unlawful conduct.', disposition: null, review_note: null, reviewer_id: null,
  summary: { orders: 2 }, account_id: 'ACC-DEMO-GBP-001',
};
const withCase = { items: [sampleCase], total: 1, limit: 100, offset: 0 };

describe('loading, empty and error states — Market Surveillance (g)', () => {
  it('announces loading while the request is in flight', () => {
    installFetchMock([...baseRoutes, { path: '/v1/surveillance/cases', respond: { pending: true } }]);
    renderScreen(<MarketSurveillance />, { user: 'demo.reviewer', at: '/surveillance' });
    const status = screen.getByText(/loading surveillance cases/i).closest('[role="status"]');
    expect(status).toHaveAttribute('aria-live', 'polite');
    expect(screen.queryByRole('table')).not.toBeInTheDocument();
    // the disclaimer is present in every state
    expect(screen.getByText(CASE_DISCLAIMER)).toBeInTheDocument();
  });

  it('explains the empty state using the real empty payload', async () => {
    installFetchMock([...baseRoutes, { path: '/v1/surveillance/cases', respond: { body: empty } }]);
    renderScreen(<MarketSurveillance />, { user: 'demo.reviewer', at: '/surveillance' });
    expect(await screen.findByText('No surveillance cases.')).toBeInTheDocument();
    expect(screen.getByText(/nothing to review/i)).toBeInTheDocument();
    expect(screen.queryByText(/loading/i)).not.toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(screen.getByText(CASE_DISCLAIMER)).toBeInTheDocument();
  });

  it('renders the API error envelope and recovers on retry', async () => {
    const user = userEvent.setup();
    const mock = installFetchMock([...baseRoutes, { path: '/v1/surveillance/cases', respond: { status: forbidden.status, body: forbidden.json } }]);
    renderScreen(<MarketSurveillance />, { user: 'demo.reviewer', at: '/surveillance' });
    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent(forbidden.json.error.code);
    expect(alert).toHaveTextContent('HTTP 403');
    expect(alert).toHaveTextContent(forbidden.json.error.message);
    expect(alert).toHaveTextContent(/switch identity/i);

    mock.on({ path: '/v1/surveillance/cases', respond: { body: empty } });
    await user.click(within(alert).getByRole('button', { name: 'Retry' }));
    expect(await screen.findByText('No surveillance cases.')).toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('survives a non-JSON 500 and a network failure', async () => {
    const mock = installFetchMock([...baseRoutes, { path: '/v1/surveillance/cases', respond: { status: 500, text: 'Internal Server Error' } }]);
    const { unmount } = renderScreen(<MarketSurveillance />, { user: 'demo.reviewer', at: '/surveillance' });
    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent('HTTP_500');
    expect(alert).toHaveTextContent('Internal Server Error');
    unmount();

    mock.on({ path: '/v1/surveillance/cases', respond: () => { throw new TypeError('Failed to fetch'); } });
    renderScreen(<MarketSurveillance />, { user: 'demo.reviewer', at: '/surveillance' });
    expect(await screen.findByRole('alert')).toHaveTextContent('NETWORK_ERROR');
  });

  it('lists a case and lets only a reviewer record a disposition with a note', async () => {
    const user = userEvent.setup();
    const mock = installFetchMock([
      ...baseRoutes,
      { path: '/v1/surveillance/cases', respond: { body: withCase } },
      { method: 'POST', path: `/v1/surveillance/cases/${sampleCase.case_id}/reviews`, respond: { status: 201, body: { ...sampleCase, status: 'CLOSED_NO_ACTION' } } },
    ]);
    const first = renderScreen(<MarketSurveillance />, { user: 'demo.trader', at: '/surveillance' });
    await user.click(await screen.findByRole('button', { name: `Open case ${sampleCase.case_id}` }));
    let dialog = await screen.findByRole('dialog', { name: `Case ${sampleCase.case_id}` });
    expect(within(dialog).getByText(sampleCase.disclaimer)).toBeInTheDocument();
    expect(within(dialog).getByText(sampleCase.evidence_hash)).toBeInTheDocument();
    expect(within(dialog).queryByRole('button', { name: /record review/i })).not.toBeInTheDocument();
    expect(within(dialog).getByText(/review form hidden/i)).toBeInTheDocument();
    first.unmount();

    renderScreen(<MarketSurveillance />, { user: 'demo.reviewer', at: '/surveillance' });
    await user.click(await screen.findByRole('button', { name: `Open case ${sampleCase.case_id}` }));
    dialog = await screen.findByRole('dialog', { name: `Case ${sampleCase.case_id}` });
    await user.click(within(dialog).getByRole('button', { name: /record review/i }));
    expect(within(dialog).getByText(/a note of at least 3 characters is required/i)).toBeInTheDocument();
    expect(mock.callsTo('POST', /reviews$/)).toHaveLength(0);
    await user.selectOptions(within(dialog).getByLabelText('Disposition'), 'CLOSED_NO_ACTION');
    await user.type(within(dialog).getByLabelText(/review note/i), 'Reviewed; consistent with the approved order.');
    await user.click(within(dialog).getByRole('button', { name: /record review/i }));
    await waitFor(() => expect(mock.callsTo('POST', /reviews$/)).toHaveLength(1));
    expect(mock.callsTo('POST', /reviews$/)[0]!.body).toEqual({ disposition: 'CLOSED_NO_ACTION', note: 'Reviewed; consistent with the approved order.' });
  });
});
