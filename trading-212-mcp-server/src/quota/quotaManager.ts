import {
  EndpointRateLimitSpec,
  PollingGuidance,
  RateLimitSnapshot,
  Trading212EndpointKey,
} from '../domain/types.js';
import { RateLimitError, SecurityControlError } from '../errors/providerErrors.js';

/**
 * Documented Trading 212 v0 beta equity endpoints and rate-limit windows.
 * Only endpoints listed here are allowlisted by the server.
 */
export const ENDPOINT_SPECS: Readonly<Record<Trading212EndpointKey, EndpointRateLimitSpec>> = {
  instruments: {
    key: 'instruments',
    method: 'GET',
    path: '/api/v0/equity/metadata/instruments',
    limit: 1,
    periodSeconds: 50,
    demoOnlyExecution: false,
  },
  account_cash: {
    key: 'account_cash',
    method: 'GET',
    path: '/api/v0/equity/account/cash',
    limit: 1,
    periodSeconds: 2,
    demoOnlyExecution: false,
  },
  account_info: {
    key: 'account_info',
    method: 'GET',
    path: '/api/v0/equity/account/info',
    limit: 1,
    periodSeconds: 30,
    demoOnlyExecution: false,
  },
  positions: {
    key: 'positions',
    method: 'GET',
    path: '/api/v0/equity/portfolio',
    limit: 1,
    periodSeconds: 5,
    demoOnlyExecution: false,
  },
  active_orders: {
    key: 'active_orders',
    method: 'GET',
    path: '/api/v0/equity/orders',
    limit: 1,
    periodSeconds: 5,
    demoOnlyExecution: false,
  },
  order_history: {
    key: 'order_history',
    method: 'GET',
    path: '/api/v0/equity/history/orders',
    limit: 6,
    periodSeconds: 60,
    demoOnlyExecution: false,
  },
  place_market_order: {
    key: 'place_market_order',
    method: 'POST',
    path: '/api/v0/equity/orders/market',
    limit: 50,
    periodSeconds: 60,
    demoOnlyExecution: true,
  },
  place_limit_order: {
    key: 'place_limit_order',
    method: 'POST',
    path: '/api/v0/equity/orders/limit',
    limit: 1,
    periodSeconds: 2,
    demoOnlyExecution: true,
  },
  place_stop_order: {
    key: 'place_stop_order',
    method: 'POST',
    path: '/api/v0/equity/orders/stop',
    limit: 1,
    periodSeconds: 2,
    demoOnlyExecution: true,
  },
  place_stop_limit_order: {
    key: 'place_stop_limit_order',
    method: 'POST',
    path: '/api/v0/equity/orders/stop_limit',
    limit: 1,
    periodSeconds: 2,
    demoOnlyExecution: true,
  },
};

export const ALLOWED_EXECUTION_ENDPOINT_PATHS = new Set<string>(
  Object.values(ENDPOINT_SPECS)
    .filter((spec) => spec.demoOnlyExecution)
    .map((spec) => spec.path),
);

export function assertEndpointAllowlisted(
  endpointKey: Trading212EndpointKey,
  method: 'GET' | 'POST',
  path: string,
): EndpointRateLimitSpec {
  const spec = ENDPOINT_SPECS[endpointKey];
  if (!spec || spec.method !== method || spec.path !== path) {
    throw new SecurityControlError(
      'ENDPOINT_NOT_ALLOWLISTED',
      `Endpoint ${method} ${path} is not in the Trading 212 allowlist.`,
      { endpointKey, method, path },
    );
  }
  return spec;
}

interface QuotaBucket {
  limit: number;
  periodSeconds: number;
  used: number;
  remaining: number;
  resetAtEpochSeconds: number;
  source: 'provider_headers' | 'local_quota_tracker';
}

export interface QuotaManagerOptions {
  readonly clock?: () => Date;
  readonly safetyBufferRequests?: number;
  readonly minPollIntervalMs?: number;
}

/**
 * Per-endpoint Trading 212 API quota manager.
 * Tracks local sliding windows and synchronizes with provider `x-ratelimit-*` headers.
 */
export class QuotaManager {
  private readonly buckets = new Map<Trading212EndpointKey, QuotaBucket>();
  private readonly clock: () => Date;
  private readonly safetyBufferRequests: number;
  private readonly minPollIntervalMs: number;

  public constructor(options: QuotaManagerOptions = {}) {
    this.clock = options.clock ?? (() => new Date());
    this.safetyBufferRequests = options.safetyBufferRequests ?? 0;
    this.minPollIntervalMs = options.minPollIntervalMs ?? 2000;
  }

  public checkAndConsume(endpointKey: Trading212EndpointKey): RateLimitSnapshot {
    const spec = ENDPOINT_SPECS[endpointKey];
    const nowEpoch = Math.floor(this.clock().getTime() / 1000);
    let bucket = this.buckets.get(endpointKey);

    if (!bucket || nowEpoch >= bucket.resetAtEpochSeconds) {
      bucket = {
        limit: spec.limit,
        periodSeconds: spec.periodSeconds,
        used: 0,
        remaining: spec.limit,
        resetAtEpochSeconds: nowEpoch + spec.periodSeconds,
        source: 'local_quota_tracker',
      };
      this.buckets.set(endpointKey, bucket);
    }

    if (bucket.remaining <= this.safetyBufferRequests) {
      const retryAfter = Math.max(1, bucket.resetAtEpochSeconds - nowEpoch);
      throw new RateLimitError(
        `Local quota guard blocked "${endpointKey}" (${spec.limit} req / ${spec.periodSeconds}s). Retry after ${retryAfter}s.`,
        retryAfter,
        {
          endpointKey,
          limit: bucket.limit,
          periodSeconds: bucket.periodSeconds,
          remaining: bucket.remaining,
          resetAtUtc: new Date(bucket.resetAtEpochSeconds * 1000).toISOString(),
        },
      );
    }

    bucket.used += 1;
    bucket.remaining = Math.max(0, bucket.remaining - 1);

    return this.toSnapshot(endpointKey, bucket);
  }

  public syncFromHeaders(
    endpointKey: Trading212EndpointKey,
    headers: Record<string, string | undefined>,
  ): RateLimitSnapshot {
    const spec = ENDPOINT_SPECS[endpointKey];
    const nowEpoch = Math.floor(this.clock().getTime() / 1000);
    const getHeader = (name: string): string | undefined => {
      const lower = name.toLowerCase();
      for (const [k, v] of Object.entries(headers)) {
        if (k.toLowerCase() === lower) {
          return v;
        }
      }
      return undefined;
    };

    const parseIntSafe = (val: string | undefined, fallback: number): number => {
      if (!val || !/^\d+$/.test(val.trim())) return fallback;
      return Number.parseInt(val.trim(), 10);
    };

    const existing = this.buckets.get(endpointKey);
    const hasProviderHeaders =
      getHeader('x-ratelimit-limit') !== undefined ||
      getHeader('x-ratelimit-remaining') !== undefined ||
      getHeader('x-ratelimit-reset') !== undefined;

    if (!hasProviderHeaders && existing) {
      return this.toSnapshot(endpointKey, existing);
    }

    const limit = parseIntSafe(getHeader('x-ratelimit-limit'), spec.limit);
    const periodSeconds = parseIntSafe(getHeader('x-ratelimit-period'), spec.periodSeconds);
    const remaining = parseIntSafe(
      getHeader('x-ratelimit-remaining'),
      existing?.remaining ?? Math.max(0, limit - 1),
    );
    const used = parseIntSafe(getHeader('x-ratelimit-used'), Math.max(0, limit - remaining));
    const resetAtEpochSeconds = parseIntSafe(
      getHeader('x-ratelimit-reset'),
      existing?.resetAtEpochSeconds ?? nowEpoch + periodSeconds,
    );

    const updated: QuotaBucket = {
      limit,
      periodSeconds,
      used,
      remaining,
      resetAtEpochSeconds,
      source: hasProviderHeaders ? 'provider_headers' : 'local_quota_tracker',
    };
    this.buckets.set(endpointKey, updated);
    return this.toSnapshot(endpointKey, updated);
  }

  public getSnapshot(endpointKey: Trading212EndpointKey): RateLimitSnapshot {
    const spec = ENDPOINT_SPECS[endpointKey];
    const nowEpoch = Math.floor(this.clock().getTime() / 1000);
    const existing = this.buckets.get(endpointKey);
    if (!existing || nowEpoch >= existing.resetAtEpochSeconds) {
      return {
        endpointKey,
        limit: spec.limit,
        periodSeconds: spec.periodSeconds,
        remaining: spec.limit,
        used: 0,
        resetAtEpochSeconds: nowEpoch + spec.periodSeconds,
        resetAtUtc: new Date((nowEpoch + spec.periodSeconds) * 1000).toISOString(),
        source: 'local_quota_tracker',
      };
    }
    return this.toSnapshot(endpointKey, existing);
  }

  public getAllSnapshots(): readonly RateLimitSnapshot[] {
    return (Object.keys(ENDPOINT_SPECS) as Trading212EndpointKey[]).map((key) =>
      this.getSnapshot(key),
    );
  }

  public buildPollingGuidance(endpointKey: Trading212EndpointKey): PollingGuidance {
    const spec = ENDPOINT_SPECS[endpointKey];
    const perRequestIntervalMs = Math.ceil((spec.periodSeconds * 1000) / Math.max(1, spec.limit));
    return {
      streamingSupported: false,
      deliveryMechanism: 'polling_with_cursor',
      recommendedMinIntervalMs: Math.max(this.minPollIntervalMs, perRequestIntervalMs),
      note: `Trading 212 beta public API does not provide real-time WebSocket streaming; poll "${spec.path}" at most ${spec.limit} time(s) per ${spec.periodSeconds}s.`,
    };
  }

  public reset(): void {
    this.buckets.clear();
  }

  private toSnapshot(endpointKey: Trading212EndpointKey, bucket: QuotaBucket): RateLimitSnapshot {
    return {
      endpointKey,
      limit: bucket.limit,
      periodSeconds: bucket.periodSeconds,
      remaining: bucket.remaining,
      used: bucket.used,
      resetAtEpochSeconds: bucket.resetAtEpochSeconds,
      resetAtUtc: new Date(bucket.resetAtEpochSeconds * 1000).toISOString(),
      source: bucket.source,
    };
  }
}
