import { Client } from '@modelcontextprotocol/sdk/client/index.js';
import { InMemoryTransport } from '@modelcontextprotocol/sdk/inMemory.js';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import type { OrderProposal } from '../../src/domain/types.js';
import { FixedClock } from '../../src/domain/types.js';
import type { SaxoMcpRuntime } from '../../src/runtime.js';
import { createSaxoMcpRuntime } from '../../src/runtime.js';

async function callToolJson(
  client: Client,
  name: string,
  args: Record<string, unknown> = {},
): Promise<{ isError: boolean; body: Record<string, unknown> }> {
  const res = await client.callTool({ name, arguments: args });
  const content = res.content as Array<{ type: string; text?: string }>;
  const text = content[0]?.text ?? '{}';
  return {
    isError: Boolean(res.isError),
    body: JSON.parse(text) as Record<string, unknown>,
  };
}

describe('MCP protocol end-to-end integration (offline SIM fixtures)', () => {
  let clock: FixedClock;
  let runtime: SaxoMcpRuntime;
  let client: Client;

  beforeEach(async () => {
    clock = new FixedClock('2026-11-28T10:00:00Z');
    runtime = createSaxoMcpRuntime({
      clock,
      approvalSigningSecret: 'integration-test-human-bridge-secret-32b',
    });
    const [clientTransport, serverTransport] = InMemoryTransport.createLinkedPair();
    client = new Client({ name: 'vitest-mcp-client', version: '0.1.0' });
    await runtime.server.connect(serverTransport);
    await client.connect(clientTransport);
  });

  afterEach(async () => {
    await client.close();
    await runtime.server.close();
  });

  it('publishes expected MCP tools and exposes NO model-controlled approval tool', async () => {
    const listed = await client.listTools();
    const names = listed.tools.map((t) => t.name);
    expect(names).toContain('search_instruments');
    expect(names).toContain('get_account');
    expect(names).toContain('get_positions');
    expect(names).toContain('get_quote');
    expect(names).toContain('propose_order');
    expect(names).toContain('submit_approved_order');
    expect(names).toContain('reconcile_proposal');
    expect(names).not.toContain('approve_proposal');
    expect(names).not.toContain('approve_order');
  });

  it('searches multiple asset classes and compares accounts & positions honestly', async () => {
    const eqSearch = await callToolJson(client, 'search_instruments', {
      assetTypes: ['Stock', 'Etf'],
    });
    expect(eqSearch.isError).toBe(false);
    expect(eqSearch.body.count).toBeGreaterThanOrEqual(4);

    const fxSearch = await callToolJson(client, 'search_instruments', {
      assetTypes: ['FxSpot'],
    });
    expect(fxSearch.isError).toBe(false);
    expect(fxSearch.body.count).toBe(2);

    const accounts = await callToolJson(client, 'get_account');
    expect(accounts.isError).toBe(false);
    expect((accounts.body.accounts as unknown[]).length).toBe(2);
    expect(String(accounts.body.simReportingNotice)).toContain('Saxo SIM');

    const positions = await callToolJson(client, 'get_positions', {
      accountKey: 'SIM-UK-MULTI-001',
    });
    expect(positions.isError).toBe(false);
    expect(positions.body.positionCount).toBe(4);
    expect(positions.body.valuedPositionCount).toBe(3);
    expect(positions.body.unvaluedPositionCount).toBe(1);

    const bondPos = (positions.body.positions as Array<Record<string, unknown>>).find(
      (p) => p.assetType === 'Bond',
    );
    expect(bondPos?.quoteStatus).toBe('UNAVAILABLE');
    expect(bondPos?.markPrice).toBeNull();
    expect(bondPos?.unrealizedPnlGbp).toBeNull();
  });

  it('rejects UIC with wrong AssetType and marks missing market data UNAVAILABLE without fabrication', async () => {
    const mismatch = await callToolJson(client, 'get_quote', {
      uic: 211,
      assetType: 'FxSpot',
    });
    expect(mismatch.isError).toBe(true);
    expect(mismatch.body.code).toBe('UIC_ASSET_TYPE_MISMATCH');

    const missingBond = await callToolJson(client, 'get_quote', {
      uic: 44102,
      assetType: 'Bond',
      accountKey: 'SIM-UK-MULTI-001',
    });
    expect(missingBond.isError).toBe(false);
    const bondQuote = missingBond.body.quote as Record<string, unknown>;
    expect(bondQuote.status).toBe('UNAVAILABLE');
    expect(bondQuote.unavailableReason).toBe('NO_SIM_FEED');
    expect(bondQuote.bid).toBeUndefined();

    const unentitled = await callToolJson(client, 'get_quote', {
      uic: 3021,
      assetType: 'Stock',
      accountKey: 'SIM-UK-MULTI-001',
    });
    expect(unentitled.isError).toBe(false);
    const unentitledQuote = unentitled.body.quote as Record<string, unknown>;
    expect(unentitledQuote.status).toBe('UNAVAILABLE');
    expect(unentitledQuote.unavailableReason).toBe('MISSING_ENTITLEMENT');
  });

  it('rejects stale quotes and unavailable market orders during proposal creation', async () => {
    // VUSA:xlon (19442/Etf) has a 900s stale quote in fixtures (> 120s limit)
    const staleProposal = await callToolJson(client, 'propose_order', {
      accountKey: 'SIM-UK-MULTI-001',
      uic: 19442,
      assetType: 'Etf',
      buySell: 'Buy',
      orderType: 'Limit',
      amount: '10',
      limitPrice: '86.15',
      durationType: 'DayOrder',
      intent: 'SIM_DEMO',
    });
    expect(staleProposal.isError).toBe(true);
    expect(staleProposal.body.code).toBe('QUOTE_STALE');

    // SHEL:xlon (3021/Stock) has MISSING_ENTITLEMENT -> Market order must be rejected
    const unquotedMarket = await callToolJson(client, 'propose_order', {
      accountKey: 'SIM-UK-MULTI-001',
      uic: 3021,
      assetType: 'Stock',
      buySell: 'Buy',
      orderType: 'Market',
      amount: '10',
      durationType: 'DayOrder',
      intent: 'SIM_DEMO',
    });
    expect(unquotedMarket.isError).toBe(true);
    expect(unquotedMarket.body.code).toBe('QUOTE_UNAVAILABLE_FOR_MARKET_ORDER');
  });

  it('enforces human approval, capability re-checks, idempotency, and audit redaction end-to-end', async () => {
    const proposed = await callToolJson(client, 'propose_order', {
      accountKey: 'SIM-UK-MULTI-001',
      uic: 211,
      assetType: 'Stock',
      buySell: 'Buy',
      orderType: 'Limit',
      amount: '20',
      limitPrice: '116.50',
      durationType: 'DayOrder',
      intent: 'SIM_DEMO',
    });
    expect(proposed.isError).toBe(false);
    const proposal = proposed.body.proposal as OrderProposal;
    expect(proposal.estimatedNotionalGbp).toBe('2330.00');

    // Attempt submission without approval -> blocked
    const noApproval = await callToolJson(client, 'submit_approved_order', {
      proposalId: proposal.proposalId,
      intent: 'SIM_DEMO',
    });
    expect(noApproval.isError).toBe(true);
    expect(noApproval.body.code).toBe('APPROVAL_REQUIRED');

    // Mint out-of-band human approval via TrustedApprovalBridge
    const receipt = runtime.approvalBridge.issueHumanApproval({
      proposal,
      approverId: 'human-uk-reviewer',
      reason: 'Approved for SIM demo',
    });

    const submitted = await callToolJson(client, 'submit_approved_order', {
      proposalId: proposal.proposalId,
      intent: 'SIM_DEMO',
      approvalReceipt: receipt as unknown as Record<string, unknown>,
    });
    expect(submitted.isError).toBe(false);
    expect(submitted.body.idempotentReplay).toBe(false);
    const firstOrderId = (submitted.body.brokerOrder as Record<string, unknown>).orderId;
    expect(String(firstOrderId)).toMatch(/^SIM-ORD-/);

    // Repeating same submission returns idempotent replay with identical orderId
    const replay = await callToolJson(client, 'submit_approved_order', {
      proposalId: proposal.proposalId,
      intent: 'SIM_DEMO',
      approvalReceipt: receipt as unknown as Record<string, unknown>,
    });
    expect(replay.isError).toBe(false);
    expect(replay.body.idempotentReplay).toBe(true);
    expect((replay.body.brokerOrder as Record<string, unknown>).orderId).toBe(firstOrderId);

    // Read-only-execution account can propose Limit order, but submit_approved_order is denied
    const eqProposalRes = await callToolJson(client, 'propose_order', {
      accountKey: 'SIM-UK-EQUITY-002',
      uic: 1489,
      assetType: 'Stock',
      buySell: 'Buy',
      orderType: 'Limit',
      amount: '50',
      limitPrice: '7.40',
      durationType: 'DayOrder',
      intent: 'SIM_DEMO',
    });
    expect(eqProposalRes.isError).toBe(false);
    const eqProposal = eqProposalRes.body.proposal as OrderProposal;
    const eqReceipt = runtime.approvalBridge.issueHumanApproval({
      proposal: eqProposal,
      approverId: 'human-uk-reviewer',
    });
    const eqSubmit = await callToolJson(client, 'submit_approved_order', {
      proposalId: eqProposal.proposalId,
      intent: 'SIM_DEMO',
      approvalReceipt: eqReceipt as unknown as Record<string, unknown>,
    });
    expect(eqSubmit.isError).toBe(true);
    expect(eqSubmit.body.code).toBe('OPERATION_NOT_PERMITTED');

    // Audit records exist with correlation IDs and zero leaked signatures
    const records = runtime.audit.getRecords();
    expect(records.length).toBeGreaterThanOrEqual(5);
    for (const rec of records) {
      expect(rec.correlationId).toMatch(/^saxo-/);
      expect(rec.configVersion).toBe('1.0.0-offline-sim');
      expect(JSON.stringify(rec)).not.toContain(receipt.signature);
    }
  });
});
