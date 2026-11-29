import { readFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { loadServerConfig } from '../src/config.js';
import { HumanApprovalAuthority, PracticeTokenAdapter } from '../src/domain/security.js';
import {
  DomainError,
  type ExposureReport,
  type PracticeProposal,
  type TransactionRecord,
} from '../src/domain/types.js';
import { OandaMcpApplication } from '../src/mcp/server.js';
import { FixtureTransport } from '../src/transport/fixture-transport.js';

const SCRIPT_DIR = dirname(fileURLToPath(import.meta.url));
const PROJECT_ROOT = resolve(SCRIPT_DIR, '..');
const CONFIG_PATH = resolve(PROJECT_ROOT, 'configs', 'practice.example.json');
const FIXTURE_DIR = resolve(PROJECT_ROOT, 'fixtures');

function heading(title: string): void {
  console.log(`\n=== ${title} ===`);
}

async function runDemo(): Promise<void> {
  const fixedNow = new Date('2026-11-26T10:30:00.000Z');
  const clock = () => new Date(fixedNow.getTime());

  const config = loadServerConfig(CONFIG_PATH);
  const transport = new FixtureTransport({
    fixtureDir: FIXTURE_DIR,
    quoteMaxAgeMs: config.quoteMaxAgeMs,
    clock,
  });

  // Out-of-band human operator signing key (never exposed to MCP tools)
  const approvalAuthority = new HumanApprovalAuthority(
    'offline-demo-out-of-band-human-approval-key-2026',
  );
  const tokenAdapter = new PracticeTokenAdapter('OANDA_PRACTICE_TOKEN', {});
  const app = new OandaMcpApplication({
    config,
    transport,
    approvalAuthority,
    tokenAdapter,
    clock,
  });

  console.log('OANDA MCP Server — Offline Practice Demo (Zero Secrets / Zero External Network)');
  console.log(
    `Mode: ${config.mode} | Environment: ${config.environment} | Account: ${config.accountId} (${config.accountCurrency}) | Config v${config.configVersion}`,
  );
  console.log(
    `Configured Order Cap: £${config.riskLimits.maxSingleOrderNotionalGbp} | Max Gross Exposure: £${config.riskLimits.maxGrossExposureGbp} | Max Margin Util: ${config.riskLimits.maxMarginUtilizationPct}%`,
  );

  // 1. Explain current simulated GBP exposure across cross-currency positions
  heading('1. Simulated Cross-Currency GBP Exposure & Reconciliation');
  const exposureEnvelope = await app.getExposure({ includePositionBreakdown: true });
  const exposure = exposureEnvelope.data as unknown as ExposureReport;

  console.log(`Correlation ID: ${exposureEnvelope.correlationId}`);
  console.log(
    `Balance: £${exposure.reconciliation.balanceAccountCcy} | Unrealized P&L: £${exposure.reconciliation.totalUnrealizedPlAccountCcy} | NAV: £${exposure.reconciliation.navAccountCcy}`,
  );
  console.log(
    `Gross Position Notional: £${exposure.reconciliation.grossPositionNotionalAccountCcy} | Margin Used: £${exposure.reconciliation.marginUsedAccountCcy} (${exposure.reconciliation.marginUtilizationPct}%) | Reconciled: ${exposure.reconciliation.reconciled} (residual £${exposure.reconciliation.triangulationResidualAccountCcy})`,
  );
  console.log('\nNet Currency Exposures (reconciled to GBP):');
  for (const ccy of exposure.currencyExposures) {
    console.log(
      `  - ${ccy.currency.padEnd(3)} | Net: ${ccy.netCurrencyAmount.padStart(12)} ${ccy.currency} | GBP Eq: £${ccy.netAccountCcyEquivalent.padStart(10)} | Pairs: ${ccy.contributingInstruments.join(', ')}`,
    );
  }

  // 2. Preview a practice order under the £5,000 cap (and show cap rejection for oversized order)
  heading('2. Practice Order Preview Under Configured Cap (£5,000)');
  try {
    await app.createPracticeProposal({
      intent: 'PRACTICE_DEMO',
      instrument: 'GBP_USD',
      side: 'BUY',
      units: '7500',
      orderType: 'MARKET',
    });
  } catch (err) {
    if (err instanceof DomainError) {
      console.log(`[Expected Cap Rejection] ${err.code}: ${err.message}`);
    }
  }

  const proposalEnvelope = await app.createPracticeProposal({
    intent: 'PRACTICE_DEMO',
    instrument: 'GBP_USD',
    side: 'BUY',
    units: '2500',
    orderType: 'MARKET',
    stopLossPrice: '1.26920',
    takeProfitPrice: '1.28420',
    rationale: 'Demo practice preview within £5,000 order cap',
  });
  const proposal = (proposalEnvelope.data as { proposal: PracticeProposal }).proposal;

  console.log(`Created Proposal: ${proposal.proposalId} (Client Order ID: ${proposal.clientOrderId})`);
  console.log(
    `Order: ${proposal.side} ${proposal.units} ${proposal.instrument} @ ${proposal.referencePrice} | Stop: ${proposal.stopLossPrice} | Target: ${proposal.takeProfitPrice}`,
  );
  console.log(
    `Notional: £${proposal.riskSummary.notionalAccountCcy} | Margin Req: £${proposal.riskSummary.marginRequiredAccountCcy} | Stop Risk: £${proposal.riskSummary.riskAmountAccountCcy} (${proposal.riskSummary.stopDistancePips} pips, ${proposal.riskSummary.riskPctOfNav}% NAV)`,
  );
  console.log(
    `Exposure Impact: £${proposal.preTradeExposureGbp} -> £${proposal.postTradeExposureGbp} | Margin Util: ${proposal.preTradeMarginUtilizationPct}% -> ${proposal.postTradeMarginUtilizationPct}%`,
  );
  console.log(`Expires At (UTC): ${proposal.expiresAt} | Hash: ${proposal.proposalHash.slice(0, 16)}...`);

  // 3. Demonstrate blocked model self-approval vs valid out-of-band human approval + reconciliation
  heading('3. Out-of-Band Human Approval & Ambiguous Timeout Recovery');
  try {
    await app.submitPracticeProposal({ proposalId: proposal.proposalId });
  } catch (err) {
    if (err instanceof DomainError) {
      console.log(`[Expected Guard] ${err.code}: ${err.message}`);
    }
  }

  const humanProof = approvalAuthority.issueHumanApproval(proposal, 'demo-operator-uk', fixedNow);
  // Simulate upstream HTTP 504 timeout after order was actually filled -> must reconcile instead of blind retry
  transport.injectAmbiguousSubmit({
    commitOrderBehindTheScenes: true,
    errorMessage: 'Simulated HTTP 504 Gateway Timeout during practice order submit',
  });

  const submitEnvelope = await app.submitPracticeProposal({
    proposalId: proposal.proposalId,
    approvalProof: humanProof,
  });
  const submission = (submitEnvelope.data as {
    submission: {
      status: string;
      transactionId: string;
      fillPrice: string;
      reconciled: boolean;
      postSubmissionExposure: ExposureReport;
    };
  }).submission;

  console.log(
    `Submission Outcome: ${submission.status} | Tx ID: ${submission.transactionId} | Fill: ${submission.fillPrice} | Transport Submit Calls: ${transport.getSubmitCallCount()} (no blind retry)`,
  );
  console.log(
    `Post-Trade Gross Exposure: £${submission.postSubmissionExposure.reconciliation.grossPositionNotionalAccountCcy} | Margin Util: ${submission.postSubmissionExposure.reconciliation.marginUtilizationPct}% | Reconciled: ${submission.reconciled}`,
  );

  // 4. Failure/Recovery Scenario: Transaction-stream gap triggers snapshot refresh
  heading('4. Failure & Recovery Scenario: Transaction-Stream Gap Refresh');
  const gapScenario = JSON.parse(
    readFileSync(join(FIXTURE_DIR, 'scenarios', 'stream-gap.json'), 'utf8'),
  ) as {
    deltaTransactions: TransactionRecord[];
    fullSnapshotTransactions: TransactionRecord[];
  };
  const currentLastId = submission.postSubmissionExposure.lastTransactionID;
  const shiftedDelta = gapScenario.deltaTransactions.map((t, idx) => ({
    ...t,
    id: (BigInt(currentLastId) + BigInt(idx === 0 ? 1 : 4)).toString(),
  }));
  const shiftedFull = gapScenario.fullSnapshotTransactions.map((t, idx) => ({
    ...t,
    id: (BigInt(currentLastId) + BigInt(idx + 1)).toString(),
  }));

  transport.injectTransactionGap(shiftedDelta, shiftedFull);
  const txEnvelope = await app.getTransactions({ sinceTransactionID: currentLastId });
  const txData = txEnvelope.data as {
    gapDetected: boolean;
    missingTransactionIDs: string[];
    snapshotRefreshed: boolean;
    lastTransactionID: string;
    transactions: TransactionRecord[];
  };

  console.log(
    `Gap Detected: ${txData.gapDetected} | Missing IDs: [${txData.missingTransactionIDs.join(', ')}] | Snapshot Refreshed: ${txData.snapshotRefreshed}`,
  );
  console.log(
    `Recovered Sequence: [${txData.transactions.map((t) => `${t.id}:${t.type}`).join(', ')}] | Latest Tx ID: ${txData.lastTransactionID}`,
  );
  console.log(`Audit Trail Recorded Events: ${app.audit.getEntries().length}`);
}

runDemo().catch((err) => {
  console.error('Demo failed:', err);
  process.exit(1);
});
