import { createHmac, randomBytes, timingSafeEqual } from 'node:crypto';
import { ApprovalError } from '../domain/errors.js';
import { computeProposalPayloadHash } from '../domain/proposals.js';
import type { ApprovalReceipt, Clock, OrderProposal } from '../domain/types.js';
import { SystemClock } from '../domain/types.js';

const DISALLOWED_APPROVER_PREFIXES = ['model:', 'llm:', 'agent:', 'assistant:', 'mcp:'];

export interface IssueApprovalParams {
  proposal: OrderProposal;
  approverId: string;
  reason?: string;
  approvalTtlSeconds?: number;
}

/**
 * Trusted out-of-band human approval bridge.
 *
 * Security boundary:
 * - The MCP server NEVER exposes an `approve_proposal` tool to the model.
 * - Only a trusted human/operator process holding the signing key can mint an
 *   HMAC-SHA256 ApprovalReceipt bound to the exact proposal payload hash and SIM environment.
 */
export class TrustedApprovalBridge {
  private readonly signingSecret: Buffer;
  private readonly clock: Clock;

  public constructor(options?: { signingSecret?: string | Buffer; clock?: Clock }) {
    this.clock = options?.clock ?? new SystemClock();
    if (options?.signingSecret) {
      this.signingSecret =
        typeof options.signingSecret === 'string'
          ? Buffer.from(options.signingSecret, 'utf-8')
          : options.signingSecret;
    } else {
      // Ephemeral per-process secret for offline/local demos — never written to disk or prompts
      this.signingSecret = randomBytes(32);
    }

    if (this.signingSecret.length < 16) {
      throw new ApprovalError(
        'WEAK_APPROVAL_SECRET',
        'TrustedApprovalBridge requires a signing secret of at least 16 bytes.',
      );
    }
  }

  /**
   * Called ONLY by a trusted human-controlled out-of-band interface (never by an MCP tool).
   */
  public issueHumanApproval(params: IssueApprovalParams): ApprovalReceipt {
    validateHumanApproverId(params.approverId);

    const now = this.clock.now();
    const proposalExpMs = Date.parse(params.proposal.expiresAtUtc);
    if (now.getTime() >= proposalExpMs) {
      throw new ApprovalError(
        'PROPOSAL_EXPIRED',
        `Cannot approve expired proposal "${params.proposal.proposalId}".`,
      );
    }

    const ttlSeconds = Math.max(10, params.approvalTtlSeconds ?? 180);
    const approvalExpMs = Math.min(proposalExpMs, now.getTime() + ttlSeconds * 1000);
    const approvedAtUtc = now.toISOString();
    const expiresAtUtc = new Date(approvalExpMs).toISOString();

    // Always recompute canonical hash from the proposal fields
    const payloadHash = computeProposalPayloadHash(params.proposal);
    const signature = this.sign({
      environment: 'SIM',
      proposalId: params.proposal.proposalId,
      payloadHash,
      approverId: params.approverId,
      approvedAtUtc,
      expiresAtUtc,
    });

    return {
      proposalId: params.proposal.proposalId,
      payloadHash,
      approverId: params.approverId,
      approvedAtUtc,
      expiresAtUtc,
      environment: 'SIM',
      ...(params.reason ? { reason: params.reason } : {}),
      signature,
    };
  }

  /**
   * Verifies that an ApprovalReceipt is cryptographically valid, bound to this exact
   * SIM proposal's immutable payload hash, issued by a human approver, and unexpired.
   */
  public verifyApprovalReceipt(
    proposal: OrderProposal,
    receipt: ApprovalReceipt | undefined | null,
  ): void {
    if (!receipt) {
      throw new ApprovalError(
        'APPROVAL_REQUIRED',
        `Human approval receipt is required before submitting SIM demo proposal "${proposal.proposalId}". Model self-approval is not permitted.`,
        { details: { proposalId: proposal.proposalId } },
      );
    }

    validateHumanApproverId(receipt.approverId);

    if (receipt.environment !== 'SIM' || proposal.environment !== 'SIM') {
      throw new ApprovalError(
        'APPROVAL_ENVIRONMENT_MISMATCH',
        `Approval receipt environment must be "SIM". Received "${String(receipt.environment)}".`,
      );
    }

    if (receipt.proposalId !== proposal.proposalId) {
      throw new ApprovalError(
        'APPROVAL_PROPOSAL_MISMATCH',
        `Approval receipt is bound to proposal "${receipt.proposalId}", not "${proposal.proposalId}".`,
      );
    }

    const expectedHash = computeProposalPayloadHash(proposal);
    if (receipt.payloadHash !== expectedHash || proposal.payloadHash !== expectedHash) {
      throw new ApprovalError(
        'APPROVAL_HASH_MISMATCH',
        `Approval receipt payload hash does not match proposal "${proposal.proposalId}". Proposal may have been modified after approval.`,
      );
    }

    const nowMs = this.clock.now().getTime();
    if (nowMs >= Date.parse(receipt.expiresAtUtc)) {
      throw new ApprovalError(
        'APPROVAL_EXPIRED',
        `Human approval receipt for proposal "${proposal.proposalId}" expired at ${receipt.expiresAtUtc}.`,
      );
    }

    if (nowMs >= Date.parse(proposal.expiresAtUtc)) {
      throw new ApprovalError(
        'PROPOSAL_EXPIRED',
        `Proposal "${proposal.proposalId}" expired at ${proposal.expiresAtUtc}.`,
      );
    }

    const expectedSignature = this.sign({
      environment: receipt.environment,
      proposalId: receipt.proposalId,
      payloadHash: receipt.payloadHash,
      approverId: receipt.approverId,
      approvedAtUtc: receipt.approvedAtUtc,
      expiresAtUtc: receipt.expiresAtUtc,
    });

    const providedBuf = Buffer.from(receipt.signature, 'hex');
    const expectedBuf = Buffer.from(expectedSignature, 'hex');
    if (
      providedBuf.length !== expectedBuf.length ||
      !timingSafeEqual(providedBuf, expectedBuf)
    ) {
      throw new ApprovalError(
        'INVALID_APPROVAL_SIGNATURE',
        `Approval receipt signature verification failed for proposal "${proposal.proposalId}".`,
      );
    }
  }

  private sign(fields: {
    environment: string;
    proposalId: string;
    payloadHash: string;
    approverId: string;
    approvedAtUtc: string;
    expiresAtUtc: string;
  }): string {
    const message = [
      fields.environment,
      fields.proposalId,
      fields.payloadHash,
      fields.approverId,
      fields.approvedAtUtc,
      fields.expiresAtUtc,
    ].join('|');
    return createHmac('sha256', this.signingSecret).update(message).digest('hex');
  }
}

function validateHumanApproverId(approverId: string): void {
  const normalized = approverId.trim().toLowerCase();
  if (!normalized || normalized.length < 3) {
    throw new ApprovalError(
      'INVALID_APPROVER_ID',
      'Human approverId must be a non-empty identifier of at least 3 characters.',
    );
  }
  for (const prefix of DISALLOWED_APPROVER_PREFIXES) {
    if (normalized.startsWith(prefix)) {
      throw new ApprovalError(
        'MODEL_APPROVAL_FORBIDDEN',
        `Approver "${approverId}" appears to be a model/agent identity. Only human out-of-band approval is permitted.`,
      );
    }
  }
}
