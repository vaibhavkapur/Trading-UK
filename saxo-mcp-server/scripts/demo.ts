import os from 'node:os';
import { Client } from '@modelcontextprotocol/sdk/client/index.js';
import { InMemoryTransport } from '@modelcontextprotocol/sdk/inMemory.js';
import { FixtureSaxoAdapter } from '../src/adapters/fixtureAdapter.js';
import { LiveEndpointBlockedError } from '../src/domain/errors.js';
import type { OrderProposal } from '../src/domain/types.js';
import { createSaxoMcpRuntime } from '../src/runtime.js';

interface ParsedToolCall {
  isError: boolean;
  data: Record<string, unknown>;
}

async function callTool(
  client: Client,
  name: string,
  args: Record<string, unknown> = {},
): Promise<ParsedToolCall> {
  const res = await client.callTool({ name, arguments: args });
  const content = res.content as Array<{ type: string; text?: string }>;
  const text = content[0]?.text ?? '{}';
  return {
    isError: Boolean(res.isError),
    data: JSON.parse(text) as Record<string, unknown>,
  };
}

function section(title: string): void {
  console.log(`\n${'='.repeat(74)}`);
  console.log(`  ${title}`);
  console.log(`${'='.repeat(74)}`);
}

async function main(): Promise<void> {
  const startedAt = performance.now();
  const runtime = createSaxoMcpRuntime();
  const [clientTransport, serverTransport] = InMemoryTransport.createLinkedPair();
  const client = new Client({ name: 'saxo-portfolio-demo', version: '0.1.0' });

  await runtime.server.connect(serverTransport);
  await client.connect(clientTransport);

  try {
    section('SAXO MCP SERVER — OFFLINE SIM PORTFOLIO DEMONSTRATION');
    console.log(
      `Environment: SIM (offline-fixture) | Node ${process.version} | ${os.platform()}/${os.arch()}`,
    );
    console.log('Secrets required: NONE | External network calls: ZERO');

    // 1. Capabilities & Auth status
    section('1. Capabilities, Redacted SIM Auth & Missing SIM Reporting Notice');
    const cap = await callTool(client, 'get_capabilities');
    const auth = cap.data.auth as Record<string, unknown>;
    const simCap = cap.data.simCapabilities as Record<string, unknown>;
    console.log('Auth status:', JSON.stringify(auth));
    console.log('SIM endpoint matrix:', JSON.stringify(simCap.endpoints, null, 2));

    // 2. Discover two asset classes in fixtures
    section('2. Multi-Asset Discovery (UK Stocks/ETFs & FX Spot)');
    const ukEquities = await callTool(client, 'search_instruments', {
      assetTypes: ['Stock', 'Etf'],
      exchangeId: 'LSE',
    });
    const fxPairs = await callTool(client, 'search_instruments', {
      assetTypes: ['FxSpot'],
    });
    const eqList = ukEquities.data.instruments as Array<Record<string, unknown>>;
    const fxList = fxPairs.data.instruments as Array<Record<string, unknown>>;
    console.log(`Found ${eqList.length} LSE Stock/ETF instruments:`);
    for (const i of eqList) {
      console.log(`  - UIC ${i.uic} | ${i.assetType} | ${i.symbol} (${i.currency}) | tick=${i.tickSize} | entitlement=${i.quoteEntitlement}`);
    }
    console.log(`Found ${fxList.length} FX Spot instruments:`);
    for (const i of fxList) {
      console.log(`  - UIC ${i.uic} | ${i.assetType} | ${i.symbol} (${i.currency}) | tick=${i.tickSize} | lot=${i.lotSize}`);
    }

    // 3. Compare account holdings
    section('3. Compare SIM Account Balances & Holdings');
    const accountsRes = await callTool(client, 'get_account');
    const accounts = accountsRes.data.accounts as Array<Record<string, unknown>>;
    for (const acc of accounts) {
      console.log(
        `  Account ${acc.accountKey} (${acc.displayName}): cash=${acc.currency} ${acc.cashBalance}, total=${acc.currency} ${acc.totalValue}, allowedAssets=[${(acc.policyAllowedAssetTypes as string[]).join(', ')}]`,
      );
    }

    const multiPositions = await callTool(client, 'get_positions', {
      accountKey: 'SIM-UK-MULTI-001',
    });
    const equityPositions = await callTool(client, 'get_positions', {
      accountKey: 'SIM-UK-EQUITY-002',
    });
    console.log(
      `\n  SIM-UK-MULTI-001 holdings: ${multiPositions.data.positionCount} total (${multiPositions.data.valuedPositionCount} valued, ${multiPositions.data.unvaluedPositionCount} unvalued due to missing SIM quote)`,
    );
    console.log(
      '  Asset-class summary (GBP, HALF_EVEN):',
      JSON.stringify(multiPositions.data.summaryByAssetClass, null, 2),
    );
    console.log(
      `\n  SIM-UK-EQUITY-002 holdings: ${equityPositions.data.positionCount} total (${equityPositions.data.valuedPositionCount} valued, ${equityPositions.data.unvaluedPositionCount} unvalued)`,
    );
    console.log(
      '  Asset-class summary (GBP, HALF_EVEN):',
      JSON.stringify(equityPositions.data.summaryByAssetClass, null, 2),
    );

    // 4. Quotes, missing data honesty, UIC/AssetType validation & live host block
    section('4. Quote Checks, Identity Guard & Live Endpoint Block');
    const aznQuote = await callTool(client, 'get_quote', {
      uic: 211,
      assetType: 'Stock',
      accountKey: 'SIM-UK-MULTI-001',
    });
    console.log('  AZN:xlon (211/Stock):', JSON.stringify(aznQuote.data.quote));

    const giltQuote = await callTool(client, 'get_quote', {
      uic: 44102,
      assetType: 'Bond',
      accountKey: 'SIM-UK-MULTI-001',
    });
    console.log('  UKT425_32 (44102/Bond — missing SIM feed, never fabricated):', JSON.stringify(giltQuote.data.quote));

    const mismatch = await callTool(client, 'get_quote', {
      uic: 211,
      assetType: 'FxSpot',
    });
    console.log('  UIC 211 with wrong AssetType FxSpot (expected rejection):', JSON.stringify(mismatch.data));

    try {
      runtime.networkPolicy.assertSimApiUrl(
        'https://gateway.saxobank.com/openapi/port/v1/accounts/me',
      );
    } catch (err) {
      if (err instanceof LiveEndpointBlockedError) {
        console.log('  Live host policy check (expected block):', JSON.stringify(err.toStructured()));
      }
    }

    // 5. Preview SIM order, enforce out-of-band human approval, submit
    section('5. SIM Order Preview, Out-of-Band Human Approval & Submission');
    const proposalRes = await callTool(client, 'propose_order', {
      accountKey: 'SIM-UK-MULTI-001',
      uic: 211,
      assetType: 'Stock',
      buySell: 'Buy',
      orderType: 'Limit',
      amount: '25',
      limitPrice: '116.50',
      durationType: 'DayOrder',
      intent: 'SIM_DEMO',
      rationale: 'Portfolio demo: previewing UK equity SIM limit buy',
    });
    const proposal = proposalRes.data.proposal as OrderProposal;
    console.log(
      `  Created proposal ${proposal.proposalId}: ${proposal.buySell} ${proposal.amount} ${proposal.symbol} @ ${proposal.limitPrice} ${proposal.instrumentCurrency} (est GBP ${proposal.estimatedNotionalGbp}, expires ${proposal.expiresAtUtc})`,
    );

    const unapproved = await callTool(client, 'submit_approved_order', {
      proposalId: proposal.proposalId,
      intent: 'SIM_DEMO',
    });
    console.log('  Unapproved submission attempt (expected block):', JSON.stringify(unapproved.data));

    // Trusted out-of-band human approval (NOT an MCP tool)
    const approvalReceipt = runtime.approvalBridge.issueHumanApproval({
      proposal,
      approverId: 'human-uk-desk-operator',
      reason: 'Reviewed SIM equity preview and GBP notional limit',
    });
    const submitted = await callTool(client, 'submit_approved_order', {
      proposalId: proposal.proposalId,
      intent: 'SIM_DEMO',
      approvalReceipt: approvalReceipt as unknown as Record<string, unknown>,
    });
    console.log('  Approved SIM demo order confirmation:', JSON.stringify(submitted.data.brokerOrder));

    // 6. Failure & Recovery Scenario: Ambiguous Timeout -> Reconciliation
    section('6. Failure & Recovery: Ambiguous Gateway Timeout + Reconciliation');
    const fxProposalRes = await callTool(client, 'propose_order', {
      accountKey: 'SIM-UK-MULTI-001',
      uic: 31,
      assetType: 'FxSpot',
      buySell: 'Buy',
      orderType: 'Limit',
      amount: '5000',
      limitPrice: '1.27420',
      durationType: 'DayOrder',
      intent: 'SIM_DEMO',
      externalReference: 'SIM-DEMO-RECON-001',
      rationale: 'Demonstrate reconciliation before retry on ambiguous timeout',
    });
    const fxProposal = fxProposalRes.data.proposal as OrderProposal;
    const fxApproval = runtime.approvalBridge.issueHumanApproval({
      proposal: fxProposal,
      approverId: 'human-uk-desk-operator',
      reason: 'Approved FX SIM order for reconciliation walkthrough',
    });

    // Inject fault: broker accepts order internally, then response times out
    if (runtime.broker instanceof FixtureSaxoAdapter) {
      runtime.broker.injectAmbiguousTimeout('SIM-DEMO-RECON-001', true);
    }

    const timeoutAttempt = await callTool(client, 'submit_approved_order', {
      proposalId: fxProposal.proposalId,
      intent: 'SIM_DEMO',
      approvalReceipt: fxApproval as unknown as Record<string, unknown>,
    });
    console.log('  1) Ambiguous timeout response:', JSON.stringify(timeoutAttempt.data));

    const blindRetry = await callTool(client, 'submit_approved_order', {
      proposalId: fxProposal.proposalId,
      intent: 'SIM_DEMO',
      approvalReceipt: fxApproval as unknown as Record<string, unknown>,
    });
    console.log('  2) Blind retry blocked until reconciled:', JSON.stringify(blindRetry.data));

    const reconciled = await callTool(client, 'reconcile_proposal', {
      proposalId: fxProposal.proposalId,
    });
    console.log(
      '  3) Reconciliation recovered existing order (no duplicate placed):',
      JSON.stringify({
        reconciliationOutcome: reconciled.data.reconciliationOutcome,
        brokerOrder: reconciled.data.brokerOrder,
      }),
    );

    // 7. Summary & Measured Metrics
    const elapsedMs = Math.round(performance.now() - startedAt);
    section('7. Measured Summary & Audit Trail');
    const auditRecords = runtime.audit.getRecords();
    console.log(`  Total audited MCP operations: ${auditRecords.length}`);
    console.log(`  Elapsed wall-clock time: ${elapsedMs} ms`);
    console.log(`  Sample correlation IDs: ${auditRecords.slice(0, 3).map((r) => r.correlationId).join(', ')}`);
  } finally {
    await client.close();
    await runtime.server.close();
  }
}

main().catch((err) => {
  console.error('Demo failed:', err);
  process.exit(1);
});
