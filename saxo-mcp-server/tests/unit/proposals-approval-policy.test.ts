import { describe, expect, it } from 'vitest';
import { loadConfigFromFile } from '../../src/config/schema.js';
import { Decimal } from '../../src/domain/decimal.js';
import {
  ApprovalError,
  CapabilityDeniedError,
  RiskLimitExceededError,
} from '../../src/domain/errors.js';
import { CapabilityPolicyEngine } from '../../src/domain/policy.js';
import { computeProposalPayloadHash, ProposalStore } from '../../src/domain/proposals.js';
import type { OrderProposal } from '../../src/domain/types.js';
import { FixedClock } from '../../src/domain/types.js';
import { DEFAULT_CONFIG_PATH } from '../../src/runtime.js';
import { TrustedApprovalBridge } from '../../src/security/approvalBridge.js';

function makeSampleProposal(clock: FixedClock, ttlSeconds = 300): OrderProposal {
  const now = clock.now();
  const expiresAtUtc = new Date(now.getTime() + ttlSeconds * 1000).toISOString();
  const hashFields = {
    environment: 'SIM' as const,
    intent: 'SIM_DEMO' as const,
    accountKey: 'SIM-UK-MULTI-001',
    uic: 211,
    assetType: 'Stock' as const,
    buySell: 'Buy' as const,
    orderType: 'Limit' as const,
    amount: '25',
    limitPrice: '116.50',
    durationType: 'DayOrder' as const,
    externalReference: 'SIM-REF-TEST-1',
    estimatedNotionalGbp: '2912.50',
    expiresAtUtc,
  };
  return {
    proposalId: 'prop-test-001',
    correlationId: 'saxo-corr-001',
    configVersion: '1.0.0-offline-sim',
    ...hashFields,
    symbol: 'AZN:xlon',
    referencePrice: '116.50',
    referencePriceSource: 'LIMIT_PRICE',
    estimatedNotionalInstrumentCurrency: '2912.50',
    instrumentCurrency: 'GBP',
    rationale: 'Unit test proposal',
    createdAtUtc: now.toISOString(),
    quoteTimestampUtc: now.toISOString(),
    quoteAgeSecondsAtProposal: 5,
    payloadHash: computeProposalPayloadHash(hashFields),
    status: 'PENDING_APPROVAL',
    approvalRequired: true,
    approvalNotice: 'Human approval required',
  };
}

describe('CapabilityPolicyEngine', () => {
  const config = loadConfigFromFile(DEFAULT_CONFIG_PATH);
  const policy = new CapabilityPolicyEngine(config);

  it('denies unpermitted asset types and operations per account', () => {
    expect(() => policy.assertAssetPermitted('SIM-UK-EQUITY-002', 'FxSpot')).toThrowError(
      CapabilityDeniedError,
    );
    expect(() => policy.assertAssetPermitted('SIM-UK-MULTI-001', 'StockOption')).toThrowError(
      CapabilityDeniedError,
    );
    expect(() =>
      policy.assertOperationPermitted('SIM-UK-EQUITY-002', 'submit_approved_order'),
    ).toThrowError(CapabilityDeniedError);
  });

  it('enforces per-asset execution disables and notional/quantity limits', () => {
    // Bond demo order execution disabled by policy override
    expect(() =>
      policy.assertOrderPermitted({
        accountKey: 'SIM-UK-MULTI-001',
        assetType: 'Bond',
        orderType: 'Limit',
        currency: 'GBP',
        amount: Decimal.parse('100'),
        notionalGbp: Decimal.parse('9800.00'),
        currentOpenPositions: 4,
        forSubmission: false,
      }),
    ).toThrowError(CapabilityDeniedError);

    // Notional above GBP 25,000 limit
    expect(() =>
      policy.assertOrderPermitted({
        accountKey: 'SIM-UK-MULTI-001',
        assetType: 'Stock',
        orderType: 'Limit',
        currency: 'GBP',
        amount: Decimal.parse('300'),
        notionalGbp: Decimal.parse('34950.00'),
        currentOpenPositions: 4,
        forSubmission: false,
      }),
    ).toThrowError(RiskLimitExceededError);
  });
});

describe('ProposalStore & TrustedApprovalBridge', () => {
  it('expires proposals deterministically as clock advances', () => {
    const clock = new FixedClock('2026-11-28T10:00:00Z');
    const store = new ProposalStore(clock);
    const proposal = makeSampleProposal(clock, 60);
    store.save(proposal);

    expect(store.get(proposal.proposalId)?.status).toBe('PENDING_APPROVAL');
    clock.advanceSeconds(61);
    expect(store.get(proposal.proposalId)?.status).toBe('EXPIRED');
  });

  it('verifies valid human approval and blocks tampering, forgery, expiry, and model self-approval', () => {
    const clock = new FixedClock('2026-11-28T10:00:00Z');
    const bridge = new TrustedApprovalBridge({
      signingSecret: 'unit-test-out-of-band-hmac-secret-key',
      clock,
    });
    const proposal = makeSampleProposal(clock, 300);

    // Model-like approver IDs are forbidden
    expect(() =>
      bridge.issueHumanApproval({ proposal, approverId: 'model:gemini-pro' }),
    ).toThrowError(ApprovalError);

    const receipt = bridge.issueHumanApproval({
      proposal,
      approverId: 'human-desk-reviewer',
      approvalTtlSeconds: 120,
    });

    expect(() => bridge.verifyApprovalReceipt(proposal, receipt)).not.toThrow();

    // Missing receipt blocked
    expect(() => bridge.verifyApprovalReceipt(proposal, undefined)).toThrowError(ApprovalError);

    // Forged signature blocked
    expect(() =>
      bridge.verifyApprovalReceipt(proposal, {
        ...receipt,
        signature: '0'.repeat(64),
      }),
    ).toThrowError(ApprovalError);

    // Tampered proposal amount invalidates payload hash
    const tampered: OrderProposal = { ...proposal, amount: '250' };
    expect(() => bridge.verifyApprovalReceipt(tampered, receipt)).toThrowError(ApprovalError);

    // Expired receipt blocked
    clock.advanceSeconds(125);
    expect(() => bridge.verifyApprovalReceipt(proposal, receipt)).toThrowError(ApprovalError);
  });
});
