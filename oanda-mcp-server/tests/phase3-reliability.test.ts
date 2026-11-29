import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';
import { DomainError, type PracticeProposal, type TransactionRecord } from '../src/domain/types.js';
import { FIXTURE_DIR, createTestHarness } from './helpers.js';

describe('Phase 3: Proposals, caps, expiring human approval, stream-gap refresh, and ambiguous retry reconciliation', () => {
  it('creates a practice proposal under cap, requires out-of-band HUMAN_OPERATOR approval, and reconciles on submit', async () => {
    const harness = createTestHarness();

    const createdRes = await harness.app.createPracticeProposal({
      intent: 'PRACTICE_DEMO',
      instrument: 'GBP_USD',
      side: 'BUY',
      units: '2500',
      orderType: 'MARKET',
      stopLossPrice: '1.26920',
      takeProfitPrice: '1.28420',
    });
    const proposal = (createdRes.data as { proposal: PracticeProposal }).proposal;

    expect(proposal.status).toBe('PENDING_HUMAN_APPROVAL');
    expect(proposal.environment).toBe('practice');
    expect(proposal.riskSummary.notionalAccountCcy).toBe('2500.00');
    expect(proposal.checks.every((c) => c.passed)).toBe(true);

    // 1. Model-controlled / missing approval must be rejected
    await expect(
      harness.app.submitPracticeProposal({ proposalId: proposal.proposalId }),
    ).rejects.toMatchObject({ code: 'MODEL_APPROVAL_FORBIDDEN' });

    const humanProof = harness.approvalAuthority.issueHumanApproval(
      proposal,
      'operator-vk',
      harness.now,
    );

    // Model impersonation rejected
    await expect(
      harness.app.submitPracticeProposal({
        proposalId: proposal.proposalId,
        approvalProof: { ...humanProof, approverType: 'MODEL' },
      }),
    ).rejects.toMatchObject({ code: 'MODEL_APPROVAL_FORBIDDEN' });

    // Tampered signature rejected
    await expect(
      harness.app.submitPracticeProposal({
        proposalId: proposal.proposalId,
        approvalProof: { ...humanProof, signature: '0'.repeat(64) },
      }),
    ).rejects.toMatchObject({ code: 'APPROVAL_INVALID' });

    // 2. Valid human approval submits and reconciles exposure
    const submittedRes = await harness.app.submitPracticeProposal({
      proposalId: proposal.proposalId,
      approvalProof: humanProof,
    });
    const submission = (submittedRes.data as {
      submission: {
        status: string;
        reconciled: boolean;
        transactionId: string;
        postSubmissionExposure: { positions: Array<{ instrument: string; units: string }> };
      };
    }).submission;

    expect(submission.status).toBe('FILLED');
    expect(submission.reconciled).toBe(true);
    expect(submission.transactionId).toBe('1006');
    const gbpUsdPos = submission.postSubmissionExposure.positions.find(
      (p) => p.instrument === 'GBP_USD',
    );
    expect(gbpUsdPos?.units).toBe('12500');
  });

  it('rejects proposals violating configured notional cap, gross exposure cap, or margin cap', async () => {
    const harness = createTestHarness();

    // Exceeds maxSingleOrderNotionalGbp (5000.00 GBP)
    await expect(
      harness.app.createPracticeProposal({
        intent: 'PRACTICE_DEMO',
        instrument: 'GBP_USD',
        side: 'BUY',
        units: '6000',
        orderType: 'MARKET',
      }),
    ).rejects.toMatchObject({ code: 'RISK_LIMIT_EXCEEDED' });

    // Tighten margin cap to verify margin utilization rejection
    const tightHarness = createTestHarness({
      configOverrides: {
        riskLimits: {
          maxSingleOrderNotionalGbp: '5000.00',
          maxGrossExposureGbp: '50000.00',
          maxNetCurrencyExposureGbp: '25000.00',
          maxMarginUtilizationPct: '2.00',
          maxRiskPerTradePct: '1.50',
          maxSpreadPips: '5.0',
        },
      },
    });

    await expect(
      tightHarness.app.createPracticeProposal({
        intent: 'PRACTICE_DEMO',
        instrument: 'GBP_USD',
        side: 'BUY',
        units: '1000',
        orderType: 'MARKET',
      }),
    ).rejects.toMatchObject({ code: 'RISK_LIMIT_EXCEEDED' });
  });

  it('enforces proposal and approval expiration and stale-quote checks', async () => {
    const harness = createTestHarness();

    const createdRes = await harness.app.createPracticeProposal({
      intent: 'PRACTICE_DEMO',
      instrument: 'GBP_USD',
      side: 'BUY',
      units: '1000',
      orderType: 'MARKET',
    });
    const proposal = (createdRes.data as { proposal: PracticeProposal }).proposal;
    const proof = harness.approvalAuthority.issueHumanApproval(
      proposal,
      'operator-vk',
      harness.now,
      5_000, // 5 second approval TTL
    );

    // Advance 10 seconds -> approval expired
    harness.advanceMs(10_000);
    await expect(
      harness.app.submitPracticeProposal({
        proposalId: proposal.proposalId,
        approvalProof: proof,
      }),
    ).rejects.toMatchObject({ code: 'APPROVAL_EXPIRED' });

    // Advance past quoteMaxAgeMs (30s) -> stale quote blocks new proposals
    harness.advanceMs(35_000);
    await expect(
      harness.app.createPracticeProposal({
        intent: 'PRACTICE_DEMO',
        instrument: 'GBP_USD',
        side: 'BUY',
        units: '1000',
        orderType: 'MARKET',
      }),
    ).rejects.toMatchObject({ code: 'STALE_QUOTE' });
  });

  it('triggers automatic snapshot refresh when a transaction-stream gap is detected', async () => {
    const harness = createTestHarness();
    const gapScenario = JSON.parse(
      readFileSync(join(FIXTURE_DIR, 'scenarios', 'stream-gap.json'), 'utf8'),
    ) as {
      deltaTransactions: TransactionRecord[];
      fullSnapshotTransactions: TransactionRecord[];
    };

    // Baseline poll sets lastKnownTransactionID = 1005
    const baseline = await harness.app.getTransactions({ sinceTransactionID: '0' });
    expect((baseline.data as { lastTransactionID: string }).lastTransactionID).toBe('1005');

    // Inject stream gap (1006, 1009 missing 1007, 1008)
    harness.transport.injectTransactionGap(
      gapScenario.deltaTransactions,
      gapScenario.fullSnapshotTransactions,
    );

    const recovered = await harness.app.getTransactions({ sinceTransactionID: '1005' });
    const data = recovered.data as {
      gapDetected: boolean;
      missingTransactionIDs: string[];
      snapshotRefreshed: boolean;
      lastTransactionID: string;
      transactions: TransactionRecord[];
    };

    expect(data.gapDetected).toBe(true);
    expect(data.missingTransactionIDs).toEqual(['1007', '1008']);
    expect(data.snapshotRefreshed).toBe(true);
    expect(data.lastTransactionID).toBe('1009');
    expect(data.transactions.map((t) => t.id)).toEqual(['1006', '1007', '1008', '1009']);
  });

  it('prevents blind submit retry on ambiguous transport failure and reconciles fills safely', async () => {
    // Case A: Upstream committed the fill behind a 504 timeout -> auto-reconciles without retrying
    const harnessA = createTestHarness();
    const propA = (
      (
        await harnessA.app.createPracticeProposal({
          intent: 'PRACTICE_DEMO',
          instrument: 'EUR_GBP',
          side: 'SELL',
          units: '-2000',
          orderType: 'MARKET',
        })
      ).data as { proposal: PracticeProposal }
    ).proposal;
    const proofA = harnessA.approvalAuthority.issueHumanApproval(
      propA,
      'operator-vk',
      harnessA.now,
    );

    harnessA.transport.injectAmbiguousSubmit({ commitOrderBehindTheScenes: true });
    const recoveredRes = await harnessA.app.submitPracticeProposal({
      proposalId: propA.proposalId,
      approvalProof: proofA,
    });
    const subA = (recoveredRes.data as { submission: { status: string; reconciled: boolean } })
      .submission;
    expect(subA.status).toBe('RECONCILED_ALREADY_FILLED');
    expect(subA.reconciled).toBe(true);
    expect(harnessA.transport.getSubmitCallCount()).toBe(1);

    // Repeating submit returns idempotent RECONCILED_ALREADY_FILLED with still only 1 broker call
    const repeatRes = await harnessA.app.submitPracticeProposal({
      proposalId: propA.proposalId,
      approvalProof: proofA,
    });
    expect((repeatRes.data as { submission: { status: string } }).submission.status).toBe(
      'RECONCILED_ALREADY_FILLED',
    );
    expect(harnessA.transport.getSubmitCallCount()).toBe(1);

    // Case B: Upstream timed out without filling -> blocks blind retry until operator reconciles
    const harnessB = createTestHarness();
    const propB = (
      (
        await harnessB.app.createPracticeProposal({
          intent: 'PRACTICE_DEMO',
          instrument: 'GBP_USD',
          side: 'BUY',
          units: '1500',
          orderType: 'MARKET',
        })
      ).data as { proposal: PracticeProposal }
    ).proposal;
    const proofB = harnessB.approvalAuthority.issueHumanApproval(
      propB,
      'operator-vk',
      harnessB.now,
    );

    harnessB.transport.injectAmbiguousSubmit({ commitOrderBehindTheScenes: false });
    await expect(
      harnessB.app.submitPracticeProposal({
        proposalId: propB.proposalId,
        approvalProof: proofB,
      }),
    ).rejects.toMatchObject({ code: 'AMBIGUOUS_SUBMISSION_REQUIRES_RECONCILIATION' });
    expect(harnessB.transport.getSubmitCallCount()).toBe(1);

    // Second blind submit attempt MUST NOT hit the broker again
    try {
      await harnessB.app.submitPracticeProposal({
        proposalId: propB.proposalId,
        approvalProof: proofB,
      });
      expect.fail('Expected blind retry to be blocked');
    } catch (err) {
      expect(err).toBeInstanceOf(DomainError);
      expect((err as DomainError).code).toBe('AMBIGUOUS_SUBMISSION_REQUIRES_RECONCILIATION');
    }
    expect(harnessB.transport.getSubmitCallCount()).toBe(1);
  });
});
