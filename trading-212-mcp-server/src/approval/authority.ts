import crypto from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';
import { ApprovalToken, OrderProposal } from '../domain/types.js';
import { ApprovalError } from '../errors/providerErrors.js';
import { SecretStore } from '../security/secretStore.js';
import { computeProposalDigest } from './digest.js';

export interface IssueApprovalInput {
  readonly proposal: OrderProposal;
  readonly approverId: string;
  readonly reason: string;
  readonly ttlSeconds?: number;
}

export interface ApprovalStore {
  save(proposal: OrderProposal): void;
  get(proposalId: string): OrderProposal | undefined;
  list(): readonly OrderProposal[];
}

export class InMemoryProposalStore implements ApprovalStore {
  private readonly store = new Map<string, OrderProposal>();

  public save(proposal: OrderProposal): void {
    this.store.set(proposal.payload.proposalId, proposal);
  }

  public get(proposalId: string): OrderProposal | undefined {
    return this.store.get(proposalId);
  }

  public list(): readonly OrderProposal[] {
    return Array.from(this.store.values());
  }
}

/**
 * Optional file-backed proposal store used by the standalone operator approval CLI
 * so proposals created in one process can be reviewed and signed out-of-band.
 */
export class FileProposalStore implements ApprovalStore {
  private readonly filePath: string;
  private readonly memory = new InMemoryProposalStore();

  public constructor(filePath: string) {
    this.filePath = filePath;
    this.loadFromDisk();
  }

  public save(proposal: OrderProposal): void {
    this.memory.save(proposal);
    this.persistToDisk();
  }

  public get(proposalId: string): OrderProposal | undefined {
    this.loadFromDisk();
    return this.memory.get(proposalId);
  }

  public list(): readonly OrderProposal[] {
    this.loadFromDisk();
    return this.memory.list();
  }

  private loadFromDisk(): void {
    if (!fs.existsSync(this.filePath)) {
      return;
    }
    const raw = fs.readFileSync(this.filePath, 'utf8').trim();
    if (!raw) return;
    const parsed = JSON.parse(raw) as Record<string, OrderProposal>;
    for (const proposal of Object.values(parsed)) {
      this.memory.save(proposal);
    }
  }

  private persistToDisk(): void {
    const dir = path.dirname(this.filePath);
    fs.mkdirSync(dir, { recursive: true });
    const record: Record<string, OrderProposal> = {};
    for (const proposal of this.memory.list()) {
      record[proposal.payload.proposalId] = proposal;
    }
    fs.writeFileSync(this.filePath, JSON.stringify(record, null, 2), 'utf8');
  }
}

/**
 * Separate trusted approval surface (out-of-band authority).
 *
 * Security boundary:
 * - Signs single-use ApprovalTokens using T212_APPROVAL_SIGNING_SECRET from SecretStore.
 * - NEVER exposed as an MCP tool; the LLM / prompt context cannot call issueApproval()
 *   or read the signing secret.
 * - Tracks consumed nonces to prevent replay attacks even if a token is re-submitted.
 */
export class TrustedApprovalAuthority {
  private readonly secretStore: SecretStore;
  private readonly clock: () => Date;
  private readonly consumedNonces = new Set<string>();

  public constructor(secretStore: SecretStore, clock: () => Date = () => new Date()) {
    this.secretStore = secretStore;
    this.clock = clock;
  }

  /**
   * Called ONLY by a trusted human/operator approval surface outside the model boundary.
   */
  public issueApproval(input: IssueApprovalInput): ApprovalToken {
    const { proposal, approverId, reason } = input;
    const cleanApprover = approverId.trim();
    const cleanReason = reason.trim();

    if (cleanApprover.length < 2) {
      throw new ApprovalError('INVALID_APPROVER', 'approverId must be a non-empty operator identifier.');
    }
    if (cleanReason.length < 3) {
      throw new ApprovalError('INVALID_APPROVAL_REASON', 'Approval reason must be provided.');
    }
    if (proposal.status !== 'PENDING_EXTERNAL_APPROVAL') {
      throw new ApprovalError(
        'PROPOSAL_NOT_PENDING',
        `Cannot approve proposal "${proposal.payload.proposalId}" in status "${proposal.status}".`,
      );
    }

    const recomputedDigest = computeProposalDigest(proposal.payload);
    if (recomputedDigest !== proposal.proposalDigest) {
      throw new ApprovalError(
        'PROPOSAL_DIGEST_MISMATCH',
        'Proposal integrity check failed before signing; payload has been mutated.',
      );
    }

    const now = this.clock();
    const proposalExpiryMs = Date.parse(proposal.payload.expiresAtUtc);
    if (now.getTime() > proposalExpiryMs) {
      throw new ApprovalError(
        'PROPOSAL_EXPIRED',
        `Cannot approve expired proposal "${proposal.payload.proposalId}".`,
      );
    }

    const ttlSeconds = input.ttlSeconds ?? 120;
    const tokenExpiryMs = Math.min(proposalExpiryMs, now.getTime() + ttlSeconds * 1000);
    const issuedAtUtc = now.toISOString();
    const expiresAtUtc = new Date(tokenExpiryMs).toISOString();
    const nonce = crypto.randomBytes(16).toString('hex');

    const signature = this.computeSignature({
      version: '1',
      proposalId: proposal.payload.proposalId,
      proposalDigest: proposal.proposalDigest,
      approverId: cleanApprover,
      reason: cleanReason,
      issuedAtUtc,
      expiresAtUtc,
      nonce,
    });

    return {
      version: '1',
      proposalId: proposal.payload.proposalId,
      proposalDigest: proposal.proposalDigest,
      approverId: cleanApprover,
      reason: cleanReason,
      issuedAtUtc,
      expiresAtUtc,
      nonce,
      signature,
    };
  }

  /**
   * Verifies an ApprovalToken against the stored proposal and marks its nonce consumed.
   * When allowReconciliationReuse is true (only for SUBMISSION_AMBIGUOUS reconciliation),
   * skips nonce-replay rejection only if the signature & digest still match.
   */
  public verifyAndConsumeToken(
    token: ApprovalToken,
    proposal: OrderProposal,
    options: { allowReconciliationReuse?: boolean } = {},
  ): void {
    if (!token || token.version !== '1') {
      throw new ApprovalError(
        'MISSING_OR_INVALID_APPROVAL_TOKEN',
        'A valid out-of-band ApprovalToken signed by the trusted approval surface is required.',
      );
    }

    if (token.proposalId !== proposal.payload.proposalId) {
      throw new ApprovalError(
        'APPROVAL_PROPOSAL_ID_MISMATCH',
        'Approval token proposalId does not match the target proposal.',
      );
    }

    const recomputedDigest = computeProposalDigest(proposal.payload);
    if (recomputedDigest !== proposal.proposalDigest) {
      throw new ApprovalError(
        'PROPOSAL_MUTATED',
        'Stored proposal failed digest integrity check; mutated proposals are refused.',
      );
    }

    if (token.proposalDigest !== recomputedDigest) {
      throw new ApprovalError(
        'APPROVAL_DIGEST_MISMATCH',
        'Approval token digest does not match the immutable proposal digest.',
      );
    }

    const nowMs = this.clock().getTime();
    const tokenExpiryMs = Date.parse(token.expiresAtUtc);
    if (Number.isNaN(tokenExpiryMs) || nowMs > tokenExpiryMs) {
      throw new ApprovalError(
        'APPROVAL_TOKEN_EXPIRED',
        'Approval token has expired and can no longer be used.',
      );
    }

    if (!options.allowReconciliationReuse && this.consumedNonces.has(token.nonce)) {
      throw new ApprovalError(
        'APPROVAL_TOKEN_REPLAYED',
        'Approval token nonce has already been consumed; replayed approvals are refused.',
      );
    }

    const expectedSignature = this.computeSignature({
      version: token.version,
      proposalId: token.proposalId,
      proposalDigest: token.proposalDigest,
      approverId: token.approverId,
      reason: token.reason,
      issuedAtUtc: token.issuedAtUtc,
      expiresAtUtc: token.expiresAtUtc,
      nonce: token.nonce,
    });

    if (!constantTimeHexEqual(token.signature, expectedSignature)) {
      throw new ApprovalError(
        'INVALID_APPROVAL_SIGNATURE',
        'Approval token signature verification failed. Model-generated or forged approvals are refused.',
      );
    }

    this.consumedNonces.add(token.nonce);
  }

  private computeSignature(fields: Omit<ApprovalToken, 'signature'>): string {
    const signingSecret = this.secretStore.require('T212_APPROVAL_SIGNING_SECRET');
    const signingInput = [
      fields.version,
      fields.proposalId,
      fields.proposalDigest,
      fields.approverId,
      fields.reason,
      fields.issuedAtUtc,
      fields.expiresAtUtc,
      fields.nonce,
    ].join('|');

    return crypto.createHmac('sha256', signingSecret).update(signingInput, 'utf8').digest('hex');
  }
}

function constantTimeHexEqual(a: string, b: string): boolean {
  if (!/^[0-9a-f]+$/i.test(a) || !/^[0-9a-f]+$/i.test(b) || a.length !== b.length) {
    return false;
  }
  const bufA = Buffer.from(a, 'hex');
  const bufB = Buffer.from(b, 'hex');
  if (bufA.length !== bufB.length) {
    return false;
  }
  return crypto.timingSafeEqual(bufA, bufB);
}
