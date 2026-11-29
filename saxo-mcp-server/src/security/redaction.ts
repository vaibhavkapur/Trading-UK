const SENSITIVE_KEY_PATTERN =
  /token|secret|password|authorization|cookie|api[-_]?key|signature|hmac|credential|bearer|private[-_]?key|client[-_]?secret/i;

const BEARER_PATTERN = /\bBearer\s+[A-Za-z0-9\-._~+/]+=*/gi;
const JWT_PATTERN = /\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b/g;

export const REDACTED_VALUE = '[REDACTED]';

export function redactString(input: string): string {
  return input
    .replace(BEARER_PATTERN, `Bearer ${REDACTED_VALUE}`)
    .replace(JWT_PATTERN, REDACTED_VALUE);
}

/**
 * Recursively scrubs credentials, tokens, signatures, and secrets from structured
 * objects before they enter logs, audit records, or error messages.
 */
export function redactSensitiveData<T>(value: T, seen = new WeakSet<object>()): T {
  if (value === null || value === undefined) {
    return value;
  }
  if (typeof value === 'string') {
    return redactString(value) as unknown as T;
  }
  if (typeof value !== 'object') {
    return value;
  }
  if (seen.has(value as object)) {
    return '[CIRCULAR]' as unknown as T;
  }
  seen.add(value as object);

  if (Array.isArray(value)) {
    return value.map((item) => redactSensitiveData(item, seen)) as unknown as T;
  }

  const result: Record<string, unknown> = {};
  for (const [key, val] of Object.entries(value as Record<string, unknown>)) {
    if (SENSITIVE_KEY_PATTERN.test(key)) {
      result[key] = REDACTED_VALUE;
    } else {
      result[key] = redactSensitiveData(val, seen);
    }
  }
  return result as T;
}

/**
 * Strips non-printable control characters from untrusted external broker/fixture
 * text fields to prevent log injection and prompt-formatting abuse.
 */
export function sanitizeUntrustedText(text: string, maxLength = 256): string {
  const cleaned = text.replace(/[\u0000-\u001F\u007F]/g, ' ').replace(/\s+/g, ' ').trim();
  return cleaned.length > maxLength ? `${cleaned.slice(0, maxLength - 3)}...` : cleaned;
}
