import crypto from 'node:crypto';
import type { IgBrokerAdapter } from '../adapters/broker.js';
import type { AppConfig } from '../config/loader.js';
import {
  computeCanonicalProposalHash,
  type TrustedApprovalAuthority,
} from '../domain/approval.js';
import type { Clock } from '../domain/clock.js';
import { evaluateProposalPolicy } from '../domain/policy.js';
import { calculateDeterministicSizing } from '../domain/sizing.js';
import type {
  DealConfirmation,
  DemoOrderProposal,
  DemoProposalRequest,
  TrustedApprovalAttestation,
} from '../domain/types.js';
import type { AuditLogger } from '../observability/audit.js';
import { redactText } from '../security/sanitize.js';

export interface ExecutionOutcome {
  success: boolean;
  proposal: DemoOrderProposal;
  confirmation: DealConfirmation | null;
  errorCode?: string;
  message: string;
}

export class DemoProposalService {
  private readonly broker: IgBrokerAdapter;
  private readonly config: AppConfig;
  private readonly clock: Clock;
  private readonly approvalAuthority: TrustedApprovalAuthority;
  private readonly audit: AuditLogger;
  private readonly proposals = new Map<string, DemoOrderProposal>();
  private readonly dealRefToProposalId = new Map<string, string>();
  private readonly pendingReconciliations = new Set<string>();

  public constructor(deps: {
    broker: IgBrokerAdapter;
    config: AppConfig;
    clock: Clock;
    approvalAuthority: TrustedApprovalAuthority;
    audit: AuditLogger;
  }) {
    this.broker = deps.broker;
    this.config = deps.config;
    this.clock = deps.clock;
    this.approvalAuthority = deps.approvalAuthority;
    this.audit = deps.audit;
  }

  public getProposal(proposalId: string): DemoOrderProposal | null {
    return this.proposals.get(proposalId) ?? null;
  }

  public listProposals(): DemoOrderProposal[] {
    return [...this.proposals.values()];
  }

  public async createProposal(request: DemoProposalRequest): Promise<DemoOrderProposal> {
    const correlationId = request.correlationId ?? `corr_${crypto.randomUUID().slice(0, 12)}`;
    const proposalId = `prop_${crypto.randomUUID().slice(0, 12)}`;
    const nowMs = this.clock.nowMs();
    const createdAtUtc = new Date(nowMs).toISOString();
    const expiresAtUtc = new Date(nowMs + this.config.riskPolicy.proposalTtlSeconds * 1000).toISOString();

    const market = await this.broker.getMarket(request.epic);
    if (!market) {
      const missingProposal: DemoOrderProposal = {
        proposalId,
        correlationId,
        configVersion: this.config.configVersion,
        status: 'REJECTED_BY_POLICY',
        intent: request.intent,
        epic: request.epic,
        instrumentName: 'UNKNOWN',
        productType: 'SPREADBET',
        direction: request.direction,
        currency: this.config.accountCurrency,
        guaranteedStop: Boolean(request.guaranteedStop),
        rationale: request.rationale,
        quotedBid: null,
        quotedOffer: null,
        quoteTimestampUtc: null,
        marketStatusAtProposal: 'OFFLINE',
        sizing: null,
        policyChecks: [
          {
            ruleId: 'MARKET_EXISTS',
            passed: false,
            severity: 'BLOCK',
            message: `Market EPIC "${request.epic}" was not found.`,
          },
        ],
        approvedToSubmitByPolicy: false,
        canonicalHash: computeCanonicalProposalHash({
          proposalId,
          configVersion: this.config.configVersion,
          intent: request.intent,
          epic: request.epic,
          direction: request.direction,
          size: request.size,
          stopDistancePoints: request.stopDistancePoints,
          limitDistancePoints: request.limitDistancePoints ?? null,
          guaranteedStop: Boolean(request.guaranteedStop),
          currency: this.config.accountCurrency,
          expiresAtUtc,
        }),
        createdAtUtc,
        expiresAtUtc,
        requiresExternalTrustedApproval: true,
      };
      this.proposals.set(proposalId, missingProposal);
      this.audit.record({
        correlationId,
        eventType: 'PROPOSAL_CREATED',
        outcome: 'BLOCKED',
        inputs: request,
        details: { proposalId, reason: 'MARKET_NOT_FOUND' },
      });
      return missingProposal;
    }

    const positions = await this.broker.getPositions();
    const sizing = calculateDeterministicSizing({
      market,
      direction: request.direction,
      size: request.size,
      stopDistancePoints: request.stopDistancePoints,
      limitDistancePoints: request.limitDistancePoints,
    });

    const evaluation = evaluateProposalPolicy({
      config: this.config,
      request,
      market,
      positions,
      sizing,
    });

    const canonicalHash = computeCanonicalProposalHash({
      proposalId,
      configVersion: this.config.configVersion,
      intent: request.intent,
      epic: market.epic,
      direction: request.direction,
      size: request.size,
      stopDistancePoints: request.stopDistancePoints,
      limitDistancePoints: request.limitDistancePoints ?? null,
      guaranteedStop: Boolean(request.guaranteedStop),
      currency: market.currencyCode,
      expiresAtUtc,
    });

    const proposal: DemoOrderProposal = {
      proposalId,
      correlationId,
      configVersion: this.config.configVersion,
      status: evaluation.passed ? 'AWAITING_TRUSTED_APPROVAL' : 'REJECTED_BY_POLICY',
      intent: request.intent,
      epic: market.epic,
      instrumentName: market.instrumentName,
      productType: market.productType,
      direction: request.direction,
      currency: market.currencyCode,
      guaranteedStop: Boolean(request.guaranteedStop),
      rationale: request.rationale,
      quotedBid: market.bid,
      quotedOffer: market.offer,
      quoteTimestampUtc: market.updateTimeUtc,
      marketStatusAtProposal: market.marketStatus,
      sizing,
      policyChecks: evaluation.checks,
      approvedToSubmitByPolicy: evaluation.passed,
      canonicalHash,
      createdAtUtc,
      expiresAtUtc,
      requiresExternalTrustedApproval: true,
    };

    this.proposals.set(proposalId, proposal);
    this.audit.record({
      correlationId,
      eventType: 'PROPOSAL_CREATED',
      outcome: evaluation.passed ? 'OK' : 'BLOCKED',
      inputs: request,
      details: {
        proposalId,
        status: proposal.status,
        failedRules: evaluation.checks.filter((c) => !c.passed).map((c) => c.ruleId),
      },
    });

    return proposal;
  }

  public async executeProposal(
    proposalId: string,
    approval: TrustedApprovalAttestation,
  ): Promise<ExecutionOutcome> {
    const proposal = this.proposals.get(proposalId);
    if (!proposal) {
      throw new Error(`Proposal "${proposalId}" not found.`);
    }

    const correlationId = proposal.correlationId;

    // Prevent blind retries when any deal reference requires reconciliation
    if (this.pendingReconciliations.size > 0) {
      this.audit.record({
        correlationId,
        eventType: 'EXECUTION_BLOCKED_UNRECONCILED',
        outcome: 'BLOCKED',
        details: { proposalId, pendingDealReferences: [...this.pendingReconciliations] },
      });
      return {
        success: false,
        proposal,
        confirmation: null,
        errorCode: 'RECONCILIATION_REQUIRED',
        message: `Execution blocked: unresolved ambiguous deal reference(s) (${[...this.pendingReconciliations].join(', ')}) must be reconciled via get_deal_confirmation before retrying.`,
      };
    }

    if (proposal.status !== 'AWAITING_TRUSTED_APPROVAL' || !proposal.approvedToSubmitByPolicy || !proposal.sizing) {
      this.audit.record({
        correlationId,
        eventType: 'EXECUTION_BLOCKED_STATE',
        outcome: 'BLOCKED',
        details: { proposalId, status: proposal.status },
      });
      return {
        success: false,
        proposal,
        confirmation: null,
        errorCode: 'PROPOSAL_NOT_EXECUTABLE',
        message: `Proposal ${proposalId} is in state ${proposal.status} and cannot be executed.`,
      };
    }

    // Check expiry prior to signature consumption
    if (this.clock.nowMs() > Date.parse(proposal.expiresAtUtc)) {
      proposal.status = 'EXPIRED';
      this.audit.record({
        correlationId,
        eventType: 'EXECUTION_BLOCKED_EXPIRED',
        outcome: 'BLOCKED',
        details: { proposalId, expiresAtUtc: proposal.expiresAtUtc },
      });
      return {
        success: false,
        proposal,
        confirmation: null,
        errorCode: 'PROPOSAL_EXPIRED',
        message: `Proposal ${proposalId} expired at ${proposal.expiresAtUtc}. Create a fresh proposal.`,
      };
    }

    // Verify trusted out-of-band approval (never model-controlled)
    const approvalCheck = this.approvalAuthority.verifyAndConsume(proposal, approval);
    if (!approvalCheck.valid) {
      this.audit.record({
        correlationId,
        eventType: 'APPROVAL_VERIFICATION_FAILED',
        outcome: 'BLOCKED',
        details: { proposalId, approverId: approval.approverId, reason: approvalCheck.reason },
      });
      return {
        success: false,
        proposal,
        confirmation: null,
        errorCode: 'UNTRUSTED_OR_INVALID_APPROVAL',
        message: approvalCheck.reason,
      };
    }

    // Re-validate fresh market quote, status, and risk caps at execution time (TOCTOU guard)
    const liveMarket = await this.broker.getMarket(proposal.epic);
    if (!liveMarket) {
      return {
        success: false,
        proposal,
        confirmation: null,
        errorCode: 'MARKET_UNAVAILABLE',
        message: `Market ${proposal.epic} could not be fetched prior to execution.`,
      };
    }

    const latestPositions = await this.broker.getPositions();
    const recheckSizing = calculateDeterministicSizing({
      market: liveMarket,
      direction: proposal.direction,
      size: proposal.sizing.size,
      stopDistancePoints: proposal.sizing.stopDistancePoints,
      limitDistancePoints: proposal.sizing.limitDistancePoints ?? undefined,
    });

    const recheck = evaluateProposalPolicy({
      config: this.config,
      request: {
        intent: proposal.intent,
        epic: proposal.epic,
        direction: proposal.direction,
        size: proposal.sizing.size,
        stopDistancePoints: proposal.sizing.stopDistancePoints,
        limitDistancePoints: proposal.sizing.limitDistancePoints ?? undefined,
        guaranteedStop: proposal.guaranteedStop,
        rationale: proposal.rationale,
        correlationId,
      },
      market: liveMarket,
      positions: latestPositions,
      sizing: recheckSizing,
    });

    if (!recheck.passed) {
      proposal.status = 'REJECTED_BY_POLICY';
      proposal.policyChecks = recheck.checks;
      proposal.approvedToSubmitByPolicy = false;
      this.audit.record({
        correlationId,
        eventType: 'EXECUTION_PREFLIGHT_REJECTED',
        outcome: 'BLOCKED',
        details: {
          proposalId,
          failedRules: recheck.checks.filter((c) => !c.passed).map((c) => c.ruleId),
        },
      });
      return {
        success: false,
        proposal,
        confirmation: null,
        errorCode: 'PREFLIGHT_POLICY_FAILED',
        message: `Execution blocked during pre-flight re-validation: ${recheck.checks
          .filter((c) => !c.passed)
          .map((c) => `${c.ruleId}: ${c.message}`)
          .join('; ')}`,
      };
    }

    const dealReference = `IGDEMO${crypto.randomBytes(6).toString('hex').toUpperCase()}`;
    proposal.dealReference = dealReference;
    this.dealRefToProposalId.set(dealReference, proposal.proposalId);

    try {
      const submission = await this.broker.submitDemoPosition({
        epic: liveMarket.epic,
        direction: proposal.direction,
        size: proposal.sizing.size,
        currencyCode: liveMarket.currencyCode,
        expiry: liveMarket.expiry,
        orderType: 'MARKET',
        stopDistance: proposal.sizing.stopDistancePoints,
        limitDistance: proposal.sizing.limitDistancePoints ?? undefined,
        guaranteedStop: proposal.guaranteedStop,
        forceOpen: true,
        dealReference,
      });

      if (submission.transportStatus === 'AMBIGUOUS_TIMEOUT') {
        proposal.status = 'EXECUTION_AMBIGUOUS_RECONCILE_REQUIRED';
        this.pendingReconciliations.add(dealReference);
        this.audit.record({
          correlationId,
          eventType: 'EXECUTION_AMBIGUOUS_TIMEOUT',
          outcome: 'PENDING_RECONCILIATION',
          details: { proposalId, dealReference },
        });
        return {
          success: false,
          proposal,
          confirmation: null,
          errorCode: 'AMBIGUOUS_SUBMISSION_RECONCILE_REQUIRED',
          message: `Submission timed out ambiguously for dealReference ${dealReference}. Do NOT retry blindly; call get_deal_confirmation to reconcile state first.`,
        };
      }

      // Mandatory deal-reference confirmation before updating state or declaring success
      const confirmation = await this.broker.getDealConfirmation(submission.dealReference);
      return this.applyConfirmationToProposal(proposal, confirmation);
    } catch (err) {
      const safeErr = redactText(err instanceof Error ? err.message : String(err));
      proposal.status = 'EXECUTION_AMBIGUOUS_RECONCILE_REQUIRED';
      this.pendingReconciliations.add(dealReference);
      this.audit.record({
        correlationId,
        eventType: 'EXECUTION_TRANSPORT_ERROR',
        outcome: 'ERROR',
        details: { proposalId, dealReference, error: safeErr },
      });
      return {
        success: false,
        proposal,
        confirmation: null,
        errorCode: 'BROKER_TRANSPORT_ERROR',
        message: `Transport error during demo submission (${safeErr}). Reconcile dealReference ${dealReference} before retrying.`,
      };
    }
  }

  public async reconcileDealReference(dealReference: string): Promise<{
    confirmation: DealConfirmation;
    proposal: DemoOrderProposal | null;
  }> {
    const confirmation = await this.broker.getDealConfirmation(dealReference);
    const proposalId = this.dealRefToProposalId.get(dealReference);
    const proposal = proposalId ? this.proposals.get(proposalId) ?? null : null;

    if (confirmation.dealStatus === 'ACCEPTED' || confirmation.dealStatus === 'REJECTED') {
      this.pendingReconciliations.delete(dealReference);
    }

    if (proposal) {
      this.applyConfirmationToProposal(proposal, confirmation);
    } else {
      this.audit.record({
        correlationId: `reconcile_${dealReference}`,
        eventType: 'DEAL_CONFIRMATION_CHECKED',
        outcome: confirmation.dealStatus === 'ACCEPTED' ? 'OK' : 'BLOCKED',
        details: {
          dealReference,
          dealStatus: confirmation.dealStatus,
          reason: confirmation.reason,
        },
      });
    }

    return { confirmation, proposal };
  }

  private applyConfirmationToProposal(
    proposal: DemoOrderProposal,
    confirmation: DealConfirmation,
  ): ExecutionOutcome {
    proposal.confirmationStatus = confirmation.dealStatus;
    proposal.confirmationReason = confirmation.reason;
    proposal.dealId = confirmation.dealId ?? undefined;

    if (confirmation.dealStatus === 'ACCEPTED') {
      proposal.status = 'EXECUTED_CONFIRMED';
      this.pendingReconciliations.delete(confirmation.dealReference);
      this.audit.record({
        correlationId: proposal.correlationId,
        eventType: 'EXECUTION_CONFIRMED',
        outcome: 'OK',
        details: {
          proposalId: proposal.proposalId,
          dealReference: confirmation.dealReference,
          dealId: confirmation.dealId,
          level: confirmation.level,
        },
      });
      return {
        success: true,
        proposal,
        confirmation,
        message: `Demo order confirmed ACCEPTED (dealId=${String(confirmation.dealId)}, level=${String(confirmation.level)}).`,
      };
    }

    proposal.status = 'EXECUTION_REJECTED_BY_BROKER';
    this.pendingReconciliations.delete(confirmation.dealReference);
    this.audit.record({
      correlationId: proposal.correlationId,
      eventType: 'EXECUTION_REJECTED_BY_BROKER',
      outcome: 'BLOCKED',
      details: {
        proposalId: proposal.proposalId,
        dealReference: confirmation.dealReference,
        dealStatus: confirmation.dealStatus,
        reason: confirmation.reason,
      },
    });
    return {
      success: false,
      proposal,
      confirmation,
      errorCode: 'DEAL_CONFIRMATION_REJECTED',
      message: `Demo deal rejected at confirmation (${confirmation.reason}). No position fill was recorded.`,
    };
  }
}
