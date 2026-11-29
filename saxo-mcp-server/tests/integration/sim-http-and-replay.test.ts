import { describe, expect, it, vi } from 'vitest';
import { FixtureSaxoAdapter } from '../../src/adapters/fixtureAdapter.js';
import { SaxoSimHttpAdapter } from '../../src/adapters/simHttpAdapter.js';
import { SimOAuthClient } from '../../src/auth/simOAuth.js';
import {
  AuthError,
  LiveEndpointBlockedError,
  ReconciliationRequiredError,
} from '../../src/domain/errors.js';
import { FixedClock } from '../../src/domain/types.js';
import { createSaxoMcpRuntime } from '../../src/runtime.js';

const SIM_OAUTH_CFG = {
  authorizationEndpoint: 'https://sim.logonvalidation.net/authorize',
  tokenEndpoint: 'https://sim.logonvalidation.net/token',
  redirectUri: 'http://localhost:8787/callback',
  clientId: 'sim-http-test-client',
  tokenExpirySkewSeconds: 60,
};

describe('SaxoSimHttpAdapter SIM-only guardrails, 401 refresh & missing quote handling', () => {
  it('blocks constructing SaxoSimHttpAdapter against a live Saxo base URL', () => {
    const oauth = new SimOAuthClient({
      config: SIM_OAUTH_CFG,
      mode: 'offline-synthetic',
    });
    expect(
      () =>
        new SaxoSimHttpAdapter({
          simBaseUrl: 'https://gateway.saxobank.com/openapi',
          oauth,
        }),
    ).toThrowError(LiveEndpointBlockedError);
  });

  it('refreshes token on HTTP 401 and returns UNAVAILABLE when Saxo SIM reports NoAccess quote', async () => {
    const clock = new FixedClock('2026-11-28T10:00:00Z');
    let detailsCalls = 0;

    const mockFetch = vi.fn(async (input: string | URL | Request) => {
      const url = String(input);
      if (url === 'https://sim.logonvalidation.net/token') {
        return new Response(
          JSON.stringify({
            access_token: 'sim-fresh-token-after-401',
            refresh_token: 'sim-refresh-2',
            expires_in: 1200,
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        );
      }

      if (url.includes('/ref/v1/instruments/details/44102/Bond')) {
        detailsCalls += 1;
        if (detailsCalls === 1) {
          return new Response('Unauthorized', { status: 401 });
        }
        return new Response(
          JSON.stringify({
            Uic: 44102,
            AssetType: 'Bond',
            Symbol: 'UKT425_32',
            Description: 'UK Gilt 4.25% 2032',
            CurrencyCode: 'GBP',
            Format: { Decimals: 2 },
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        );
      }

      if (url.includes('/trade/v1/infoprices?Uic=44102&AssetType=Bond')) {
        return new Response(
          JSON.stringify({
            Quote: {
              PriceTypeBid: 'NoAccess',
              PriceTypeAsk: 'NoAccess',
              MarketState: 'Unavailable',
            },
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        );
      }

      return new Response('Not Found', { status: 404 });
    });

    const oauth = new SimOAuthClient({
      config: SIM_OAUTH_CFG,
      mode: 'sim-oauth',
      clock,
      fetchFn: mockFetch as typeof fetch,
      initialTokenSet: {
        environment: 'SIM',
        tokenType: 'Bearer',
        accessToken: 'sim-stale-before-401',
        refreshToken: 'sim-refresh-1',
        issuedAtUtc: '2026-11-28T09:50:00Z',
        expiresAtUtc: '2026-11-28T10:15:00Z',
      },
    });

    const adapter = new SaxoSimHttpAdapter({
      simBaseUrl: 'https://gateway.saxobank.com/sim/openapi',
      oauth,
      fetchFn: mockFetch as typeof fetch,
      clock,
    });

    const quote = await adapter.getQuote(44102, 'Bond', 120);
    expect(quote.status).toBe('UNAVAILABLE');
    if (quote.status === 'UNAVAILABLE') {
      expect(quote.unavailableReason).toBe('MISSING_ENTITLEMENT');
    }
    expect(detailsCalls).toBe(2);
    expect(adapter.getSimCapabilities().endpoints.historicalPerformanceReporting).toBe(
      'UNAVAILABLE_IN_SIM',
    );
  });

  it('surfaces AuthError when 401 persists after refresh', async () => {
    const clock = new FixedClock('2026-11-28T10:00:00Z');
    const mockFetch = vi.fn(async (input: string | URL | Request) => {
      if (String(input) === 'https://sim.logonvalidation.net/token') {
        return new Response(
          JSON.stringify({ access_token: 'still-invalid', expires_in: 600 }),
          { status: 200 },
        );
      }
      return new Response('Unauthorized', { status: 401 });
    });

    const oauth = new SimOAuthClient({
      config: SIM_OAUTH_CFG,
      mode: 'sim-oauth',
      clock,
      fetchFn: mockFetch as typeof fetch,
      initialTokenSet: {
        environment: 'SIM',
        tokenType: 'Bearer',
        accessToken: 'bad-token',
        refreshToken: 'refresh-token',
        issuedAtUtc: '2026-11-28T09:50:00Z',
        expiresAtUtc: '2026-11-28T10:15:00Z',
      },
    });

    const adapter = new SaxoSimHttpAdapter({
      simBaseUrl: 'https://gateway.saxobank.com/sim/openapi',
      oauth,
      fetchFn: mockFetch as typeof fetch,
      clock,
    });

    await expect(adapter.listAccounts()).rejects.toThrowError(AuthError);
  });
});

describe('Replay tests: ambiguous timeout reconciliation before retry', () => {
  it('recovers an already-accepted SIM order after ambiguous timeout without placing a duplicate', async () => {
    const clock = new FixedClock('2026-11-28T10:00:00Z');
    const runtime = createSaxoMcpRuntime({
      clock,
      approvalSigningSecret: 'replay-test-secret-key-32-bytes!',
    });

    const { proposal } = await runtime.service.proposeOrder({
      accountKey: 'SIM-UK-MULTI-001',
      uic: 31,
      assetType: 'FxSpot',
      buySell: 'Buy',
      orderType: 'Limit',
      amount: '5000',
      limitPrice: '1.27420',
      durationType: 'DayOrder',
      intent: 'SIM_DEMO',
      externalReference: 'REPLAY-ACCEPTED-001',
    });

    const receipt = runtime.approvalBridge.issueHumanApproval({
      proposal,
      approverId: 'human-ops-lead',
    });

    // Inject fault: broker accepts order, then response times out
    (runtime.broker as FixtureSaxoAdapter).injectAmbiguousTimeout(
      'REPLAY-ACCEPTED-001',
      true,
    );

    await expect(
      runtime.service.submitApprovedOrder({
        proposalId: proposal.proposalId,
        intent: 'SIM_DEMO',
        approvalReceipt: receipt,
      }),
    ).rejects.toThrowError(ReconciliationRequiredError);

    // Blind retry MUST be blocked until reconciled
    await expect(
      runtime.service.submitApprovedOrder({
        proposalId: proposal.proposalId,
        intent: 'SIM_DEMO',
        approvalReceipt: receipt,
      }),
    ).rejects.toThrowError(ReconciliationRequiredError);

    // Reconcile recovers the existing SIM order
    const reconciled = await runtime.service.reconcileProposal(proposal.proposalId);
    expect(reconciled.reconciliationOutcome).toBe('ORDER_CONFIRMED_ON_BROKER');
    expect(reconciled.proposal.status).toBe('SUBMITTED');
    expect(reconciled.brokerOrder?.orderId).toMatch(/^SIM-ORD-/);
  });

  it('allows controlled resubmission only after reconciliation confirms broker has no order', async () => {
    const clock = new FixedClock('2026-11-28T10:00:00Z');
    const runtime = createSaxoMcpRuntime({
      clock,
      approvalSigningSecret: 'replay-test-secret-key-32-bytes!',
    });

    const { proposal } = await runtime.service.proposeOrder({
      accountKey: 'SIM-UK-MULTI-001',
      uic: 211,
      assetType: 'Stock',
      buySell: 'Buy',
      orderType: 'Limit',
      amount: '10',
      limitPrice: '116.50',
      durationType: 'DayOrder',
      intent: 'SIM_DEMO',
      externalReference: 'REPLAY-ABSENT-002',
    });

    const receipt = runtime.approvalBridge.issueHumanApproval({
      proposal,
      approverId: 'human-ops-lead',
    });

    // Inject fault: request failed BEFORE reaching broker
    (runtime.broker as FixtureSaxoAdapter).injectAmbiguousTimeout(
      'REPLAY-ABSENT-002',
      false,
    );

    await expect(
      runtime.service.submitApprovedOrder({
        proposalId: proposal.proposalId,
        intent: 'SIM_DEMO',
        approvalReceipt: receipt,
      }),
    ).rejects.toThrowError(ReconciliationRequiredError);

    const reconciled = await runtime.service.reconcileProposal(proposal.proposalId);
    expect(reconciled.reconciliationOutcome).toBe('ORDER_NOT_FOUND_SAFE_TO_RESUBMIT');
    expect(reconciled.proposal.status).toBe('PENDING_APPROVAL');

    // Now controlled retry succeeds cleanly
    const submitted = await runtime.service.submitApprovedOrder({
      proposalId: proposal.proposalId,
      intent: 'SIM_DEMO',
      approvalReceipt: receipt,
    });
    expect(submitted.brokerOrder.orderId).toMatch(/^SIM-ORD-/);
    expect(submitted.proposal.status).toBe('SUBMITTED');
  });
});
