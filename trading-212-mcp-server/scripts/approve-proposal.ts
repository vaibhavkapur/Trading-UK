/**
 * Separate Trusted Approval Surface (Operator CLI).
 *
 * Runs strictly out-of-band from the MCP server and LLM prompt context.
 * Inspects a stored proposal, verifies its canonical SHA-256 digest, and signs
 * a single-use ApprovalToken using T212_APPROVAL_SIGNING_SECRET.
 *
 * Usage:
 *   T212_APPROVAL_SIGNING_SECRET=... npm run approve -- \
 *     --proposal-id prop_xxxx \
 *     --digest <64-char-sha256> \
 *     --approver operator.alice \
 *     --reason "Reviewed demo ETF limit order" \
 *     --confirm-demo-approval
 */

import path from 'node:path';
import { FileProposalStore, TrustedApprovalAuthority } from '../src/approval/authority.js';
import { computeProposalDigest } from '../src/approval/digest.js';
import { SecretStore } from '../src/security/secretStore.js';

function parseArgs(argv: string[]): Record<string, string | boolean> {
  const result: Record<string, string | boolean> = {};
  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i]!;
    if (!arg.startsWith('--')) continue;
    const key = arg.slice(2);
    const next = argv[i + 1];
    if (!next || next.startsWith('--')) {
      result[key] = true;
    } else {
      result[key] = next;
      i += 1;
    }
  }
  return result;
}

function main(): void {
  const args = parseArgs(process.argv.slice(2));
  const storePath = path.resolve(
    typeof args.store === 'string'
      ? args.store
      : process.env.T212_PROPOSAL_STORE_PATH ?? './artifacts/proposals.json',
  );
  const store = new FileProposalStore(storePath);

  if (args.list) {
    const proposals = store.list();
    console.log(JSON.stringify({ count: proposals.length, proposals }, null, 2));
    return;
  }

  const proposalId = typeof args['proposal-id'] === 'string' ? args['proposal-id'] : '';
  const digest = typeof args.digest === 'string' ? args.digest : '';
  const approver = typeof args.approver === 'string' ? args.approver : '';
  const reason = typeof args.reason === 'string' ? args.reason : '';
  const confirmed = args['confirm-demo-approval'] === true;

  if (!proposalId || !digest || !approver || !reason || !confirmed) {
    console.error(
      'Usage: npm run approve -- --proposal-id <id> --digest <sha256> --approver <id> --reason "<text>" --confirm-demo-approval [--store <path>]',
    );
    console.error('   or: npm run approve -- --list [--store <path>]');
    process.exit(2);
  }

  const proposal = store.get(proposalId);
  if (!proposal) {
    console.error(`Proposal "${proposalId}" not found in ${storePath}`);
    process.exit(1);
  }

  const recomputed = computeProposalDigest(proposal.payload);
  if (recomputed !== digest || proposal.proposalDigest !== digest) {
    console.error('Digest verification failed! Proposal may have been mutated or wrong digest given.');
    process.exit(1);
  }

  const secretStore = new SecretStore({ generateEphemeralApprovalSecret: false });
  if (!secretStore.has('T212_APPROVAL_SIGNING_SECRET')) {
    console.error(
      'T212_APPROVAL_SIGNING_SECRET must be set in environment to match the running MCP server.',
    );
    process.exit(1);
  }

  const authority = new TrustedApprovalAuthority(secretStore);
  const token = authority.issueApproval({
    proposal,
    approverId: approver,
    reason,
  });

  console.log(JSON.stringify({ approvalToken: token }, null, 2));
}

main();
