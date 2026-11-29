/**
 * Recursive secret redaction and untrusted text sanitization.
 * Ensures credentials, auth headers, approval signing keys, and tokens
 * never leak into logs, audit files, or tool error responses.
 */

const SENSITIVE_KEY_PATTERNS: readonly RegExp[] = [
  /authorization/i,
  /api[-_]?key/i,
  /secret/i,
  /password/i,
  /passwd/i,
  /credential/i,
  /private[-_]?key/i,
  /bearer/i,
  /cookie/i,
  /set-cookie/i,
];

const INLINE_SECRET_PATTERNS: readonly RegExp[] = [
  /(Authorization\s*:\s*)(?:Bearer\s+|Basic\s+)?[^\s,;'"}\]]+/gi,
  /(Bearer\s+)[A-Za-z0-9._~+/=-]{6,}/gi,
  /(Basic\s+)[A-Za-z0-9+/=]{6,}/gi,
  /((?:api[_-]?key|secret|token|password)\s*[=:]\s*["']?)[^\s"',;}\]]+/gi,
];

const REDACTED = '[REDACTED]';

export class Redactor {
  private readonly secretLiterals = new Set<string>();

  public registerSecret(value: string | undefined | null): void {
    if (value && value.length >= 4) {
      this.secretLiterals.add(value);
    }
  }

  public redactString(input: string): string {
    let output = input;

    for (const secret of this.secretLiterals) {
      if (output.includes(secret)) {
        output = output.split(secret).join(REDACTED);
      }
    }

    for (const pattern of INLINE_SECRET_PATTERNS) {
      output = output.replace(pattern, `$1${REDACTED}`);
    }

    return output;
  }

  public redactValue(value: unknown, depth = 0): unknown {
    if (depth > 12) {
      return '[MAX_DEPTH_TRUNCATED]';
    }
    if (value === null || value === undefined) {
      return value;
    }
    if (typeof value === 'string') {
      return this.redactString(value);
    }
    if (typeof value === 'number' || typeof value === 'boolean') {
      return value;
    }
    if (typeof value === 'bigint') {
      return value.toString();
    }
    if (value instanceof Error) {
      return {
        name: value.name,
        message: this.redactString(value.message),
      };
    }
    if (Array.isArray(value)) {
      return value.map((item) => this.redactValue(item, depth + 1));
    }
    if (typeof value === 'object') {
      const result: Record<string, unknown> = {};
      for (const [key, val] of Object.entries(value as Record<string, unknown>)) {
        if (this.isSensitiveKey(key)) {
          result[key] = REDACTED;
        } else {
          result[key] = this.redactValue(val, depth + 1);
        }
      }
      return result;
    }
    return '[UNSERIALIZABLE]';
  }

  private isSensitiveKey(key: string): boolean {
    return SENSITIVE_KEY_PATTERNS.some((pattern) => pattern.test(key));
  }
}

/**
 * Strip ASCII control characters (except space) from untrusted broker metadata strings
 * so terminal logs and structured payloads remain safe and readable.
 */
export function sanitizeUntrustedText(input: string, maxLength = 256): string {
  const cleaned = input.replace(/[\u0000-\u001F\u007F]/g, ' ').trim();
  if (cleaned.length <= maxLength) {
    return cleaned;
  }
  return `${cleaned.slice(0, maxLength - 3)}...`;
}
