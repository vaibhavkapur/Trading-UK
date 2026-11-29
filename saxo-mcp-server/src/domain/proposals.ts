import { createHash } from 'node:crypto';
import { ProposalError } from './errors.js';
import type { Clock, OrderProposal, ProposalStatus } from './types.js';
import { SystemClock } from './types.js';

export interface HashableProposalFields {
  environment: string;
  intent: string;
  accountKey: string;
  uic: number;
  assetType: string;
  buySell: string;
  orderType: string;
  amount: string;
  limitPrice: string | null;
  durationType: string;
  externalReference: string;
  estimatedNotionalGbp: string;
  expiresAtUtc: string;
}

/**
 * Deterministic SHA-256 fingerprint over all immutable economic and execution
 * parameters of an order proposal. Any tampering invalidates human approval.
 */
export function computeProposalPayloadHash(fields: HashableProposalFields): string {
  const canonical = JSON.stringify({
    accountKey: fields.accountKey,
    amount: fields.amount,
    assetType: fields.assetType,
    buySell: fields.buySell,
    durationType: fields.durationType,
    environment: fields.environment,
    estimatedNotionalGbp: fields.estimatedNotionalGbp,
    expiresAtUtc: fields.expiresAtUtc,
    externalReference: fields.externalReference,
    intent: fields.intent,
    limitPrice: fields.limitPrice,
    orderType: fields.orderType,
    uic: fields.uic,
  });
  return createHash('sha256').update(canonical).digest('hex');
}

/**
 * Expiring in-memory store for SIM order proposals with deterministic clock checks
 * and guarded state transitions.
 */
export class ProposalStore {
  private readonly proposals = new Map<string, OrderProposal>();
  private readonly clock: Clock;

  public constructor(clock: Clock = new SystemClock()) {
    this.clock = clock;
  }

  public save(proposal: OrderProposal): OrderProposal {
    if (this.proposals.has(proposal.proposalId)) {
      throw new ProposalError(
        'PROPOSAL_DUPLICATE_ID',
        `Proposal "${proposal.proposalId}" already exists.`,
      );
    }
    this.proposals.set(proposal.proposalId, cloneProposal(proposal));
    return cloneProposal(proposal);
  }

  public get(proposalId: string): OrderProposal | null {
    const existing = this.proposals.get(proposalId);
    if (!existing) {
      return null;
    }
    this.refreshExpiryInPlace(existing);
    return cloneProposal(existing);
  }

  public getOrThrow(proposalId: string): OrderProposal {
    const found = this.get(proposalId);
    if (!found) {
      throw new ProposalError(
        'PROPOSAL_NOT_FOUND',
        `Order proposal "${proposalId}" was not found.`,
        { details: { proposalId } },
      );
    }
    return found;
  }

  public list(accountKey?: string): OrderProposal[] {
    const results: OrderProposal[] = [];
    for (const proposal of this.proposals.values()) {
      this.refreshExpiryInPlace(proposal);
      if (!accountKey || proposal.accountKey === accountKey) {
        results.push(cloneProposal(proposal));
      }
    }
    return results.sort((a, b) => b.createdAtUtc.localeCompare(a.createdAtUtc));
  }

  public isExpired(proposal: OrderProposal): boolean {
    return this.clock.now().getTime() >= Date.parse(proposal.expiresAtUtc);
  }

  public updateStatus(
    proposalId: string,
    status: ProposalStatus,
    patch?: Partial<Pick<OrderProposal, 'brokerOrderId' | 'submittedAtUtc' | 'reconciliationNote' | 'lastError'>>,
  ): OrderProposal {
    const existing = this.proposals.get(proposalId);
    if (!existing) {
      throw new ProposalError(
        'PROPOSAL_NOT_FOUND',
        `Order proposal "${proposalId}" was not found.`,
      );
    }
    existing.status = status;
    if (patch?.brokerOrderId !== undefined) existing.brokerOrderId = patch.brokerOrderId;
    if (patch?.submittedAtUtc !== undefined) existing.submittedAtUtc = patch.submittedAtUtc;
    if (patch?.reconciliationNote !== undefined) {
      existing.reconciliationNote = patch.reconciliationNote;
    }
    if (patch?.lastError !== undefined) existing.lastError = patch.lastError;
    return cloneProposal(existing);
  }

  private refreshExpiryInPlace(proposal: OrderProposal): void {
    if (
      (proposal.status === 'PENDING_APPROVAL' || proposal.status === 'APPROVED') &&
      this.isExpired(proposal)
    ) {
      proposal.status = 'EXPIRED';
    }
  }
}

function cloneProposal(p: OrderProposal): OrderProposal {
  return { ...p };
}
