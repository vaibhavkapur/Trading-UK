import crypto from 'node:crypto';
import type { Clock } from './clock.js';
import type { DemoOrderProposal, TrustedApprovalAttestation } from './types.js';

const FORBIDDEN_MODEL_APPROVER_PATTERN =
  /(assistant|model|llm|agent|claude|gemini|gpt|autopilot|bot|ai[_-]?self)/i;

export function computeCanonicalProposalHash(params: {
  proposalId: string;
  configVersion: string;
  intent: string;
  epic: string;
  direction: string;
  size: string;
  stopDistancePoints: string;
  limitDistancePoints: string | null;
  guaranteedStop: boolean;
  currency: string;
  expiresAtUtc: string;
}): string {
  const canonicalPayload = JSON.stringify({
    proposalId: params.proposalId,
    configVersion: params.configVersion,
    intent: params.intent,
    epic: params.epic,
    direction: params.direction,
    size: params.size,
    stopDistancePoints: params.stopDistancePoints,
    limitDistancePoints: params.limitDistancePoints,
    guaranteedStop: params.guaranteedStop,
    currency: params.currency,
    expiresAtUtc: params.expiresAtUtc,
  });
  return crypto.createHash('sha256').update(canonicalPayload).digest('hex');
}

export interface ApprovalVerificationResult {
  valid: boolean;
  reason: string;
}

/**
 * Trusted out-of-band approval verifier.
 *
 * Security model:
 * - The HMAC signing key lives ONLY in the host operator process (never exposed
 *   through MCP tools or prompts), ensuring an LLM cannot self-approve proposals.
 * - Signatures bind proposalId + canonicalHash + approverId + approvedAtUtc + expiresAtUtc.
 * - Model/agent identities are explicitly denied even if a key were somehow misused.
 * - Consumed approvals are tracked to prevent replay attacks.
 */
export class TrustedApprovalAuthority {
  private readonly signingKey: Buffer;
  private readonly clock: Clock;
  private readonly consumedProposalIds = new Set<string>();

  public constructor(clock: Clock, signingKeyHex?: string) {
    this.clock = clock;
    this.signingKey = signingKeyHex
      ? Buffer.from(signingKeyHex, 'hex')
      : crypto.randomBytes(32);
  }

  private signPayload(payload: Omit<TrustedApprovalAttestation, 'signature'>): string {
    const serialized = [
      payload.proposalId,
      payload.canonicalHash,
      payload.approverId,
      payload.approvedAtUtc,
      payload.expiresAtUtc,
    ].join('|');
    return crypto.createHmac('sha256', this.signingKey).update(serialized).digest('hex');
  }

  /**
   * Out-of-band operator method (NEVER exposed as an MCP tool).
   * Used by human CLI confirmation, external approval service, or integration tests.
   */
  public issueTrustedApproval(
    proposal: DemoOrderProposal,
    approverId: string,
  ): TrustedApprovalAttestation {
    const trimmedApprover = approverId.trim();
    if (!trimmedApprover) {
      throw new Error('Approver identity must be a non-empty human/operator identifier.');
    }
    if (FORBIDDEN_MODEL_APPROVER_PATTERN.test(trimmedApprover)) {
      throw new Error(
        `MODEL_APPROVER_FORBIDDEN: Approver "${trimmedApprover}" appears to be a model/agent identity. Human or external trusted approval is required.`,
      );
    }

    const base: Omit<TrustedApprovalAttestation, 'signature'> = {
      proposalId: proposal.proposalId,
      canonicalHash: proposal.canonicalHash,
      approverId: trimmedApprover,
      approvedAtUtc: this.clock.nowIso(),
      expiresAtUtc: proposal.expiresAtUtc,
    };

    return {
      ...base,
      signature: this.signPayload(base),
    };
  }

  public verifyAndConsume(
    proposal: DemoOrderProposal,
    attestation: TrustedApprovalAttestation,
  ): ApprovalVerificationResult {
    if (this.consumedProposalIds.has(proposal.proposalId)) {
      return {
        valid: false,
        reason: 'APPROVAL_REPLAY_DETECTED: Proposal approval has already been consumed.',
      };
    }

    if (FORBIDDEN_MODEL_APPROVER_PATTERN.test(attestation.approverId)) {
      return {
        valid: false,
        reason: `MODEL_APPROVER_FORBIDDEN: Approver "${attestation.approverId}" is not a permitted human/trusted operator.`,
      };
    }

    if (attestation.proposalId !== proposal.proposalId) {
      return {
        valid: false,
        reason: 'PROPOSAL_ID_MISMATCH: Approval token does not match target proposalId.',
      };
    }

    if (attestation.canonicalHash !== proposal.canonicalHash) {
      return {
        valid: false,
        reason: 'PROPOSAL_HASH_MISMATCH: Proposal parameters were altered or hash does not match.',
      };
    }

    const nowMs = this.clock.nowMs();
    const approvalExpiryMs = Date.parse(attestation.expiresAtUtc);
    const proposalExpiryMs = Date.parse(proposal.expiresAtUtc);
    if (
      Number.isNaN(approvalExpiryMs) ||
      Number.isNaN(proposalExpiryMs) ||
      nowMs > approvalExpiryMs ||
      nowMs > proposalExpiryMs
    ) {
      return {
        valid: false,
        reason: 'APPROVAL_OR_PROPOSAL_EXPIRED: Approval or proposal TTL has elapsed.',
      };
    }

    const expectedSig = this.signPayload({
      proposalId: attestation.proposalId,
      canonicalHash: attestation.canonicalHash,
      approverId: attestation.approverId,
      approvedAtUtc: attestation.approvedAtUtc,
      expiresAtUtc: attestation.expiresAtUtc,
    });

    const providedBuf = Buffer.from(attestation.signature, 'utf8');
    const expectedBuf = Buffer.from(expectedSig, 'utf8');
    const sigValid =
      providedBuf.length === expectedBuf.length && crypto.timingSafeEqual(providedBuf, expectedBuf);

    if (!sigValid) {
      return {
        valid: false,
        reason: 'INVALID_APPROVAL_SIGNATURE: Approval attestation failed cryptographic verification.',
      };
    }

    this.consumedProposalIds.add(proposal.proposalId);
    return {
      valid: true,
      reason: `Verified trusted out-of-band approval from "${attestation.approverId}".`,
    };
  }
}
