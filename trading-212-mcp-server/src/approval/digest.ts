import crypto from 'node:crypto';
import { CanonicalProposalPayload } from '../domain/types.js';

/**
 * Produce a deterministic canonical JSON string with sorted keys at every object depth.
 */
export function canonicalJsonStringify(value: unknown): string {
  if (value === null || typeof value !== 'object') {
    return JSON.stringify(value);
  }
  if (Array.isArray(value)) {
    return `[${value.map((item) => canonicalJsonStringify(item)).join(',')}]`;
  }
  const entries = Object.entries(value as Record<string, unknown>)
    .filter(([, val]) => val !== undefined)
    .sort(([a], [b]) => a.localeCompare(b));
  const serialized = entries
    .map(([key, val]) => `${JSON.stringify(key)}:${canonicalJsonStringify(val)}`)
    .join(',');
  return `{${serialized}}`;
}

/**
 * Computes the immutable SHA-256 hex digest over a canonical order proposal payload.
 * Any single-bit mutation to account, ticker, side, quantity, price, endpoint, or expiry
 * produces a different digest.
 */
export function computeProposalDigest(payload: CanonicalProposalPayload): string {
  const canonical = canonicalJsonStringify(payload);
  return crypto.createHash('sha256').update(canonical, 'utf8').digest('hex');
}
