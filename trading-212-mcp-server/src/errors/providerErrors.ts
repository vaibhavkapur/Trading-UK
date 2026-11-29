import { Redactor } from '../security/redactor.js';

export type ErrorCategory =
  | 'VALIDATION'
  | 'SECURITY'
  | 'APPROVAL'
  | 'RATE_LIMIT'
  | 'UNSUPPORTED_OPERATION'
  | 'STALE_DATA'
  | 'PROVIDER'
  | 'RECONCILIATION'
  | 'INTERNAL';

export interface StructuredErrorOptions {
  readonly code: string;
  readonly category: ErrorCategory;
  readonly message: string;
  readonly retryable?: boolean;
  readonly retryAfterSeconds?: number;
  readonly httpStatus?: number;
  readonly details?: Record<string, unknown>;
  readonly cause?: unknown;
}

export class Trading212McpError extends Error {
  public readonly code: string;
  public readonly category: ErrorCategory;
  public readonly retryable: boolean;
  public readonly retryAfterSeconds?: number;
  public readonly httpStatus?: number;
  public readonly details?: Record<string, unknown>;

  public constructor(options: StructuredErrorOptions) {
    super(options.message, { cause: options.cause });
    this.name = 'Trading212McpError';
    this.code = options.code;
    this.category = options.category;
    this.retryable = options.retryable ?? false;
    this.retryAfterSeconds = options.retryAfterSeconds;
    this.httpStatus = options.httpStatus;
    this.details = options.details;
  }

  public toPublicError(redactor: Redactor): {
    code: string;
    category: ErrorCategory;
    message: string;
    retryable: boolean;
    retryAfterSeconds?: number;
    details?: Record<string, unknown>;
  } {
    return {
      code: this.code,
      category: this.category,
      message: redactor.redactString(this.message),
      retryable: this.retryable,
      retryAfterSeconds: this.retryAfterSeconds,
      details: this.details
        ? (redactor.redactValue(this.details) as Record<string, unknown>)
        : undefined,
    };
  }
}

export class ValidationError extends Trading212McpError {
  public constructor(message: string, details?: Record<string, unknown>) {
    super({
      code: 'VALIDATION_ERROR',
      category: 'VALIDATION',
      message,
      retryable: false,
      details,
    });
    this.name = 'ValidationError';
  }
}

export class SecurityControlError extends Trading212McpError {
  public constructor(code: string, message: string, details?: Record<string, unknown>) {
    super({
      code,
      category: 'SECURITY',
      message,
      retryable: false,
      details,
    });
    this.name = 'SecurityControlError';
  }
}

export class ApprovalError extends Trading212McpError {
  public constructor(code: string, message: string, details?: Record<string, unknown>) {
    super({
      code,
      category: 'APPROVAL',
      message,
      retryable: false,
      details,
    });
    this.name = 'ApprovalError';
  }
}

export class RateLimitError extends Trading212McpError {
  public constructor(
    message: string,
    retryAfterSeconds: number,
    details?: Record<string, unknown>,
  ) {
    super({
      code: 'RATE_LIMITED',
      category: 'RATE_LIMIT',
      message,
      retryable: true,
      retryAfterSeconds: Math.max(1, Math.ceil(retryAfterSeconds)),
      httpStatus: 429,
      details,
    });
    this.name = 'RateLimitError';
  }
}

export class UnsupportedOperationError extends Trading212McpError {
  public constructor(code: string, message: string, details?: Record<string, unknown>) {
    super({
      code,
      category: 'UNSUPPORTED_OPERATION',
      message,
      retryable: false,
      details,
    });
    this.name = 'UnsupportedOperationError';
  }
}

export class StaleDataError extends Trading212McpError {
  public constructor(message: string, details?: Record<string, unknown>) {
    super({
      code: 'STALE_DATA',
      category: 'STALE_DATA',
      message,
      retryable: true,
      details,
    });
    this.name = 'StaleDataError';
  }
}

export class ReconciliationError extends Trading212McpError {
  public constructor(code: string, message: string, details?: Record<string, unknown>) {
    super({
      code,
      category: 'RECONCILIATION',
      message,
      retryable: false,
      details,
    });
    this.name = 'ReconciliationError';
  }
}

export interface RawProviderErrorInput {
  readonly status: number;
  readonly endpointKey: string;
  readonly bodyText?: string;
  readonly headers?: Record<string, string | undefined>;
  readonly nowMs?: number;
}

/**
 * Maps raw Trading 212 HTTP error responses into typed, redacted structured errors
 * without leaking credentials, authorization headers, or raw stack traces.
 */
export function mapProviderHttpError(
  input: RawProviderErrorInput,
  redactor: Redactor,
): Trading212McpError {
  const nowSeconds = Math.floor((input.nowMs ?? Date.now()) / 1000);
  const safeBody = input.bodyText ? redactor.redactString(input.bodyText).slice(0, 400) : '';

  let parsedBody: Record<string, unknown> | undefined;
  if (safeBody.trim().startsWith('{')) {
    try {
      parsedBody = JSON.parse(safeBody) as Record<string, unknown>;
    } catch {
      parsedBody = undefined;
    }
  }

  const providerCode =
    typeof parsedBody?.code === 'string'
      ? parsedBody.code
      : typeof parsedBody?.errorCode === 'string'
        ? parsedBody.errorCode
        : undefined;
  const providerMessage =
    typeof parsedBody?.message === 'string'
      ? redactor.redactString(parsedBody.message)
      : safeBody || `HTTP ${input.status}`;

  // Rate limiting (HTTP 429)
  if (input.status === 429) {
    const resetHeader =
      input.headers?.['x-ratelimit-reset'] ?? input.headers?.['X-RateLimit-Reset'];
    const retryAfterHeader =
      input.headers?.['retry-after'] ?? input.headers?.['Retry-After'];
    let retryAfterSeconds = 5;
    if (resetHeader && /^\d+$/.test(resetHeader)) {
      retryAfterSeconds = Math.max(1, Number.parseInt(resetHeader, 10) - nowSeconds);
    } else if (retryAfterHeader && /^\d+$/.test(retryAfterHeader)) {
      retryAfterSeconds = Math.max(1, Number.parseInt(retryAfterHeader, 10));
    }

    return new RateLimitError(
      `Trading 212 rate limit exceeded on endpoint "${input.endpointKey}". Retry after ${retryAfterSeconds}s.`,
      retryAfterSeconds,
      {
        endpointKey: input.endpointKey,
        providerCode: providerCode ?? 'TOO_MANY_REQUESTS',
      },
    );
  }

  // Unsupported ISA / Invest operations or account-type restrictions
  const lowerMsg = providerMessage.toLowerCase();
  if (
    providerCode === 'ISA_ORDER_UNSUPPORTED' ||
    providerCode === 'INVEST_OPERATION_UNSUPPORTED' ||
    providerCode === 'ACCOUNT_TYPE_UNSUPPORTED' ||
    lowerMsg.includes('isa') ||
    lowerMsg.includes('unsupported for invest') ||
    lowerMsg.includes('not supported for this account')
  ) {
    return new UnsupportedOperationError(
      providerCode ?? 'UNSUPPORTED_ACCOUNT_OPERATION',
      `Operation on endpoint "${input.endpointKey}" is not supported for this Trading 212 account type (ISA/Invest restriction).`,
      {
        endpointKey: input.endpointKey,
        httpStatus: input.status,
        providerCode,
      },
    );
  }

  // Authentication / authorization failures — never leak credentials or auth headers
  if (input.status === 401) {
    return new Trading212McpError({
      code: 'PROVIDER_AUTH_FAILED',
      category: 'PROVIDER',
      message:
        'Trading 212 demo API authentication failed (HTTP 401). Verify T212_DEMO_API_KEY in SecretStore; credentials are omitted from logs.',
      retryable: false,
      httpStatus: 401,
      details: { endpointKey: input.endpointKey },
    });
  }

  if (input.status === 403) {
    return new UnsupportedOperationError(
      'PROVIDER_SCOPE_FORBIDDEN',
      `Trading 212 API key lacks permission for "${input.endpointKey}" or operation is forbidden for the account (HTTP 403).`,
      { endpointKey: input.endpointKey, httpStatus: 403, providerCode },
    );
  }

  if (input.status === 404) {
    return new Trading212McpError({
      code: 'PROVIDER_NOT_FOUND',
      category: 'PROVIDER',
      message: `Requested Trading 212 resource was not found on "${input.endpointKey}".`,
      retryable: false,
      httpStatus: 404,
      details: { endpointKey: input.endpointKey, providerCode },
    });
  }

  if (input.status === 400 || input.status === 422) {
    return new Trading212McpError({
      code: providerCode ?? 'PROVIDER_BAD_REQUEST',
      category: 'PROVIDER',
      message: `Trading 212 rejected the request on "${input.endpointKey}": ${providerMessage}`,
      retryable: false,
      httpStatus: input.status,
      details: { endpointKey: input.endpointKey, providerCode },
    });
  }

  if (input.status === 408 || input.status === 504) {
    return new Trading212McpError({
      code: 'PROVIDER_TIMEOUT',
      category: 'PROVIDER',
      message: `Trading 212 request timed out on "${input.endpointKey}" (HTTP ${input.status}). Reconcile order state before any retry.`,
      retryable: true,
      httpStatus: input.status,
      details: { endpointKey: input.endpointKey },
    });
  }

  return new Trading212McpError({
    code: providerCode ?? 'PROVIDER_UNAVAILABLE',
    category: 'PROVIDER',
    message: `Trading 212 upstream error on "${input.endpointKey}" (HTTP ${input.status}).`,
    retryable: input.status >= 500,
    httpStatus: input.status,
    details: { endpointKey: input.endpointKey, providerCode },
  });
}
