import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';
import { loadConfigFile } from '../src/config/loader.js';
import { FixedClock } from '../src/domain/clock.js';
import { createIgMcpRuntime } from '../src/runtime.js';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const projectRoot = path.resolve(__dirname, '..');

function setupRuntime(initialIso = '2026-11-28T10:30:00.000Z') {
  const config = loadConfigFile(path.resolve(projectRoot, 'configs/default.offline.json'));
  const clock = new FixedClock(initialIso);
  const runtime = createIgMcpRuntime({
    config,
    baseDir: projectRoot,
    clock,
    disableAuditFile: true,
  });
  return { runtime, clock, config };
}

describe('Policy controls, risk limits, and deal confirmation semantics', () => {
  it('rejects proposals on CLOSED markets', async () => {
    const { runtime } = setupRuntime();
    const prop = await runtime.proposalService.createProposal({
      intent: 'DEMO',
      epic: 'KA.D.AZN.DAILY.IP',
      direction: 'BUY',
      size: '1',
      stopDistancePoints: '30',
      rationale: 'Attempt on closed market',
    });

    expect(prop.approvedToSubmitByPolicy).toBe(false);
    expect(prop.status).toBe('REJECTED_BY_POLICY');
    expect(prop.policyChecks.find((c) => c.ruleId === 'MARKET_TRADEABLE')?.passed).toBe(false);
  });

  it('rejects proposals on STALE quotes', async () => {
    const { runtime } = setupRuntime();
    const prop = await runtime.proposalService.createProposal({
      intent: 'DEMO',
      epic: 'CS.D.USCGC.TODAY.IP',
      direction: 'BUY',
      size: '1',
      stopDistancePoints: '10',
      rationale: 'Attempt on stale quote',
    });

    expect(prop.approvedToSubmitByPolicy).toBe(false);
    expect(prop.policyChecks.find((c) => c.ruleId === 'QUOTE_FRESHNESS')?.passed).toBe(false);
  });

  it('blocks invalid stop distances (too tight normal & guaranteed) and invalid sizes', async () => {
    const { runtime } = setupRuntime();

    // Stop below minNormalStopOrLimitDistance (6 pts)
    const tightStop = await runtime.proposalService.createProposal({
      intent: 'DEMO',
      epic: 'IX.D.FTSE.DAILY.IP',
      direction: 'BUY',
      size: '1',
      stopDistancePoints: '3',
      rationale: 'Too tight normal stop',
    });
    expect(tightStop.approvedToSubmitByPolicy).toBe(false);
    expect(tightStop.policyChecks.find((c) => c.ruleId === 'STOP_DISTANCE_BOUNDS')?.passed).toBe(
      false,
    );

    // Stop valid for normal (8 pts) but below minControlledRiskStopDistance (12 pts)
    const tightGuaranteed = await runtime.proposalService.createProposal({
      intent: 'DEMO',
      epic: 'IX.D.FTSE.DAILY.IP',
      direction: 'BUY',
      size: '1',
      stopDistancePoints: '8',
      guaranteedStop: true,
      rationale: 'Too tight guaranteed stop',
    });
    expect(tightGuaranteed.approvedToSubmitByPolicy).toBe(false);
    expect(
      tightGuaranteed.policyChecks.find((c) => c.ruleId === 'STOP_DISTANCE_BOUNDS')?.passed,
    ).toBe(false);

    // Size below minDealSize (0.5) and misaligned with step (0.1)
    const badSize = await runtime.proposalService.createProposal({
      intent: 'DEMO',
      epic: 'IX.D.FTSE.DAILY.IP',
      direction: 'BUY',
      size: '0.25',
      stopDistancePoints: '20',
      rationale: 'Invalid size and step',
    });
    expect(badSize.approvedToSubmitByPolicy).toBe(false);
    expect(badSize.policyChecks.find((c) => c.ruleId === 'SIZE_BOUNDS')?.passed).toBe(false);
    expect(badSize.policyChecks.find((c) => c.ruleId === 'SIZE_STEP_INCREMENT')?.passed).toBe(false);
  });

  it('blocks proposals exceeding single-trade max risk or single/total exposure caps', async () => {
    const { runtime } = setupRuntime();

    // Size 10 * 100pt stop = £1000 max risk (> £500 cap) and £82,465 notional (> £50,000 cap)
    const oversized = await runtime.proposalService.createProposal({
      intent: 'DEMO',
      epic: 'IX.D.FTSE.DAILY.IP',
      direction: 'BUY',
      size: '10',
      stopDistancePoints: '100',
      rationale: 'Oversized risk and exposure',
    });

    expect(oversized.approvedToSubmitByPolicy).toBe(false);
    expect(oversized.policyChecks.find((c) => c.ruleId === 'MAX_RISK_PER_TRADE')?.passed).toBe(false);
    expect(
      oversized.policyChecks.find((c) => c.ruleId === 'MAX_SINGLE_POSITION_EXPOSURE')?.passed,
    ).toBe(false);
  });

  it('produces NO fill and NO misleading success when broker deal confirmation is REJECTED', async () => {
    const { runtime } = setupRuntime();
    const beforePositions = await runtime.broker.getPositions();

    const prop = await runtime.proposalService.createProposal({
      intent: 'DEMO',
      epic: 'IX.D.FTSE.DAILY.IP',
      direction: 'BUY',
      size: '2',
      stopDistancePoints: '40',
      rationale: 'Broker rejection verification',
    });
    expect(prop.approvedToSubmitByPolicy).toBe(true);

    const approval = runtime.approvalAuthority.issueTrustedApproval(prop, 'human:risk-officer');
    runtime.offlineAdapter!.setNextSimulatedOutcome('REJECT_INSUFFICIENT_FUNDS');

    const result = await runtime.proposalService.executeProposal(prop.proposalId, approval);
    expect(result.success).toBe(false);
    expect(result.errorCode).toBe('DEAL_CONFIRMATION_REJECTED');
    expect(result.confirmation?.dealStatus).toBe('REJECTED');
    expect(result.confirmation?.reason).toBe('INSUFFICIENT_FUNDS');
    expect(result.proposal.status).toBe('EXECUTION_REJECTED_BY_BROKER');

    const afterPositions = await runtime.broker.getPositions();
    expect(afterPositions.aggregate.positionCount).toBe(beforePositions.aggregate.positionCount);
  });

  it('enforces TOCTOU pre-flight check if market goes stale or closes before execution', async () => {
    const { runtime } = setupRuntime();
    const prop = await runtime.proposalService.createProposal({
      intent: 'DEMO',
      epic: 'IX.D.FTSE.DAILY.IP',
      direction: 'BUY',
      size: '1',
      stopDistancePoints: '30',
      rationale: 'TOCTOU stale guard check',
    });
    expect(prop.approvedToSubmitByPolicy).toBe(true);

    const approval = runtime.approvalAuthority.issueTrustedApproval(prop, 'human:trader');
    // Market transitions to CLOSED between proposal and execution
    runtime.offlineAdapter!.patchMarket('IX.D.FTSE.DAILY.IP', { marketStatus: 'CLOSED' });

    const result = await runtime.proposalService.executeProposal(prop.proposalId, approval);
    expect(result.success).toBe(false);
    expect(result.errorCode).toBe('PREFLIGHT_POLICY_FAILED');
  });

  it('blocks blind retry on ambiguous timeout until deal confirmation reconciles state', async () => {
    const { runtime } = setupRuntime();
    const beforePositions = await runtime.broker.getPositions();

    const prop1 = await runtime.proposalService.createProposal({
      intent: 'DEMO',
      epic: 'IX.D.FTSE.DAILY.IP',
      direction: 'BUY',
      size: '1',
      stopDistancePoints: '30',
      rationale: 'Ambiguous timeout test',
    });
    const approval1 = runtime.approvalAuthority.issueTrustedApproval(prop1, 'human:trader');
    runtime.offlineAdapter!.setNextSimulatedOutcome('AMBIGUOUS_TIMEOUT_THEN_ACCEPT');

    const exec1 = await runtime.proposalService.executeProposal(prop1.proposalId, approval1);
    expect(exec1.success).toBe(false);
    expect(exec1.errorCode).toBe('AMBIGUOUS_SUBMISSION_RECONCILE_REQUIRED');
    expect(exec1.proposal.dealReference).toBeDefined();

    // Position is NOT yet added locally before confirmation!
    const midPositions = await runtime.broker.getPositions();
    expect(midPositions.aggregate.positionCount).toBe(beforePositions.aggregate.positionCount);

    // Attempting a second order before reconciliation must be blocked
    const prop2 = await runtime.proposalService.createProposal({
      intent: 'DEMO',
      epic: 'IX.D.FTSE.DAILY.IP',
      direction: 'BUY',
      size: '1',
      stopDistancePoints: '30',
      rationale: 'Blind retry attempt',
    });
    const approval2 = runtime.approvalAuthority.issueTrustedApproval(prop2, 'human:trader');
    const blockedRetry = await runtime.proposalService.executeProposal(prop2.proposalId, approval2);
    expect(blockedRetry.success).toBe(false);
    expect(blockedRetry.errorCode).toBe('RECONCILIATION_REQUIRED');

    // Reconcile the ambiguous dealReference -> resolves ACCEPTED and commits position once
    const reconciled = await runtime.proposalService.reconcileDealReference(
      exec1.proposal.dealReference!,
    );
    expect(reconciled.confirmation.dealStatus).toBe('ACCEPTED');
    expect(reconciled.proposal?.status).toBe('EXECUTED_CONFIRMED');

    const afterPositions = await runtime.broker.getPositions();
    expect(afterPositions.aggregate.positionCount).toBe(beforePositions.aggregate.positionCount + 1);
  });

  it('blocks execution after proposal TTL expires', async () => {
    const { runtime, clock } = setupRuntime();
    const prop = await runtime.proposalService.createProposal({
      intent: 'DEMO',
      epic: 'IX.D.FTSE.DAILY.IP',
      direction: 'BUY',
      size: '1',
      stopDistancePoints: '30',
      rationale: 'Expiry check',
    });
    const approval = runtime.approvalAuthority.issueTrustedApproval(prop, 'human:trader');

    // Advance past 120s TTL
    clock.advanceMs(125_000);
    const res = await runtime.proposalService.executeProposal(prop.proposalId, approval);
    expect(res.success).toBe(false);
    expect(res.errorCode).toBe('PROPOSAL_EXPIRED');
    expect(res.proposal.status).toBe('EXPIRED');
  });
});
