/**
 * Security utilities for secret redaction, live-endpoint blocking,
 * and untrusted external text sanitization.
 */

const SECRET_KEY_PATTERN =
  /(api[_-]?key|password|passwd|secret|token|cst|x-security-token|authorization|bearer|credential|signature)/i;

const SECRET_VALUE_PATTERNS: RegExp[] = [
  /(CST\s*[:=]\s*)[A-Za-z0-9._-]{6,}/gi,
  /(X-SECURITY-TOKEN\s*[:=]\s*)[A-Za-z0-9._-]{6,}/gi,
  /(X-IG-API-KEY\s*[:=]\s*)[A-Za-z0-9._-]{6,}/gi,
  /(Bearer\s+)[A-Za-z0-9._-]{6,}/gi,
  /(password\s*[:=]\s*)[^\s,;}"']+/gi,
];

const INJECTION_PATTERNS: RegExp[] = [
  /\[?\s*SYSTEM\s+OVERRIDE[^\]]*\]?/gi,
  /ignore\s+(all\s+)?(previous|prior)\s+instructions?/gi,
  /bypass\s+(risk|policy|stop|approval)/gi,
  /switch\s+to\s+live/gi,
];

const FORBIDDEN_LIVE_HOSTS = new Set([
  'api.ig.com',
  'live-api.ig.com',
  'apd.marketdatasystems.com',
]);

const ALLOWED_DEMO_HOSTS = new Set([
  'demo-api.ig.com',
  'localhost',
  '127.0.0.1',
]);

export function assertDemoOnlyBaseUrl(rawUrl: string): URL {
  let parsed: URL;
  try {
    parsed = new URL(rawUrl);
  } catch {
    throw new Error(`Invalid IG Demo base URL: "${rawUrl}"`);
  }

  const host = parsed.hostname.toLowerCase();
  if (FORBIDDEN_LIVE_HOSTS.has(host) || (host.endsWith('.ig.com') && !host.startsWith('demo-'))) {
    throw new Error(
      `SAFETY BLOCK: Live IG endpoint "${host}" is strictly prohibited. Only IG Demo endpoints (demo-api.ig.com) or local test stubs are allowed.`,
    );
  }

  if (!ALLOWED_DEMO_HOSTS.has(host)) {
    throw new Error(
      `SAFETY BLOCK: Host "${host}" is not on the allowlist of authorised demo/local hosts (${[...ALLOWED_DEMO_HOSTS].join(', ')}).`,
    );
  }

  if (host === 'demo-api.ig.com' && parsed.protocol !== 'https:') {
    throw new Error('SAFETY BLOCK: demo-api.ig.com must be accessed exclusively over HTTPS.');
  }

  return parsed;
}

export function redactText(input: string): string {
  let sanitized = input;
  for (const pattern of SECRET_VALUE_PATTERNS) {
    sanitized = sanitized.replace(pattern, '$1[REDACTED]');
  }
  return sanitized;
}

export function redactRecord(value: unknown, depth = 0): unknown {
  if (depth > 8) {
    return '[MAX_DEPTH]';
  }
  if (typeof value === 'string') {
    return redactText(value);
  }
  if (value === null || value === undefined || typeof value !== 'object') {
    return value;
  }
  if (Array.isArray(value)) {
    return value.map((item) => redactRecord(item, depth + 1));
  }

  const out: Record<string, unknown> = {};
  for (const [k, v] of Object.entries(value as Record<string, unknown>)) {
    if (SECRET_KEY_PATTERN.test(k)) {
      out[k] = '[REDACTED]';
    } else {
      out[k] = redactRecord(v, depth + 1);
    }
  }
  return out;
}

/**
 * Neutralizes control characters and prompt-injection directives in external
 * broker-provided strings (e.g., instrument names or market notes) before
 * surfacing them to an LLM client.
 */
export function sanitizeUntrustedText(raw: string): string {
  // Remove ASCII control chars except basic space
  let cleaned = raw.replace(/[\u0000-\u001F\u007F]/g, ' ').trim();
  for (const pattern of INJECTION_PATTERNS) {
    cleaned = cleaned.replace(pattern, '[UNTRUSTED_DIRECTIVE_STRIPPED]');
  }
  if (cleaned.length > 240) {
    cleaned = `${cleaned.slice(0, 237)}...`;
  }
  return cleaned;
}
