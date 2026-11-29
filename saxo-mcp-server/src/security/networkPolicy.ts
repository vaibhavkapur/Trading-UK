import { LiveEndpointBlockedError } from '../domain/errors.js';

const ALLOWED_SIM_API_HOSTS = new Set(['gateway.saxobank.com']);
const ALLOWED_SIM_OAUTH_HOSTS = new Set(['sim.logonvalidation.net']);

const BLOCKED_LIVE_HOSTS = new Set([
  'live.logonvalidation.net',
  'streaming.saxobank.com',
]);

/**
 * Enforces SIM-only network access. Live Saxo endpoints and arbitrary non-SIM hosts
 * are unconditionally blocked at both the network policy and OAuth layers.
 */
export class NetworkPolicy {
  private readonly allowedApiHosts: Set<string>;
  private readonly allowedOAuthHosts: Set<string>;

  public constructor(options?: {
    allowedApiHosts?: string[];
    allowedOAuthHosts?: string[];
  }) {
    this.allowedApiHosts = new Set(options?.allowedApiHosts ?? [...ALLOWED_SIM_API_HOSTS]);
    this.allowedOAuthHosts = new Set(
      options?.allowedOAuthHosts ?? [...ALLOWED_SIM_OAUTH_HOSTS],
    );
  }

  public assertSimApiUrl(rawUrl: string): URL {
    const url = parseUrlStrict(rawUrl);

    if (url.protocol !== 'https:') {
      throw new LiveEndpointBlockedError(
        'INSECURE_SCHEME_BLOCKED',
        `Saxo SIM API requests require HTTPS. Blocked URL: ${url.origin}${url.pathname}`,
        { details: { host: url.hostname, protocol: url.protocol } },
      );
    }

    const host = url.hostname.toLowerCase();
    if (BLOCKED_LIVE_HOSTS.has(host)) {
      throw new LiveEndpointBlockedError(
        'LIVE_ENDPOINT_BLOCKED',
        `Live Saxo host "${host}" is unconditionally blocked by NetworkPolicy.`,
        { details: { host, pathname: url.pathname } },
      );
    }

    if (!this.allowedApiHosts.has(host)) {
      throw new LiveEndpointBlockedError(
        'DISALLOWED_HOST',
        `Host "${host}" is not in the Saxo SIM API allowlist.`,
        { details: { host, allowedHosts: [...this.allowedApiHosts] } },
      );
    }

    // Saxo OpenAPI differentiates SIM vs LIVE by the /sim/openapi path prefix on gateway.saxobank.com.
    // Any /openapi path without /sim/ hits the LIVE gateway and MUST be blocked.
    const normalizedPath = url.pathname.replace(/\/+/g, '/');
    if (normalizedPath === '/openapi' || normalizedPath.startsWith('/openapi/')) {
      throw new LiveEndpointBlockedError(
        'LIVE_ENDPOINT_BLOCKED',
        `Live Saxo OpenAPI path "${normalizedPath}" on "${host}" is unconditionally blocked. Only "/sim/openapi/*" is permitted.`,
        { details: { host, pathname: normalizedPath } },
      );
    }

    if (normalizedPath !== '/sim/openapi' && !normalizedPath.startsWith('/sim/openapi/')) {
      throw new LiveEndpointBlockedError(
        'LIVE_ENDPOINT_BLOCKED',
        `Path "${normalizedPath}" on "${host}" is outside the "/sim/openapi/" SIM boundary and is blocked.`,
        { details: { host, pathname: normalizedPath } },
      );
    }

    return url;
  }

  public assertSimOAuthUrl(rawUrl: string): URL {
    const url = parseUrlStrict(rawUrl);

    if (url.protocol !== 'https:') {
      throw new LiveEndpointBlockedError(
        'INSECURE_SCHEME_BLOCKED',
        `Saxo SIM OAuth endpoints require HTTPS. Blocked URL: ${url.origin}${url.pathname}`,
        { details: { host: url.hostname, protocol: url.protocol } },
      );
    }

    const host = url.hostname.toLowerCase();
    if (BLOCKED_LIVE_HOSTS.has(host) || host.startsWith('live.')) {
      throw new LiveEndpointBlockedError(
        'LIVE_ENDPOINT_BLOCKED',
        `Live Saxo OAuth host "${host}" is unconditionally blocked by NetworkPolicy.`,
        { details: { host } },
      );
    }

    if (!this.allowedOAuthHosts.has(host)) {
      throw new LiveEndpointBlockedError(
        'DISALLOWED_HOST',
        `OAuth host "${host}" is not in the Saxo SIM OAuth allowlist.`,
        { details: { host, allowedHosts: [...this.allowedOAuthHosts] } },
      );
    }

    return url;
  }

  public assertSimTokenAllowedForUrl(
    tokenEnvironment: string,
    rawUrl: string,
  ): URL {
    if (tokenEnvironment !== 'SIM') {
      throw new LiveEndpointBlockedError(
        'NON_SIM_TOKEN_REJECTED',
        `Only SIM-scoped tokens are permitted. Rejected token with environment "${tokenEnvironment}".`,
        { details: { tokenEnvironment } },
      );
    }
    return this.assertSimApiUrl(rawUrl);
  }
}

function parseUrlStrict(rawUrl: string): URL {
  try {
    return new URL(rawUrl);
  } catch {
    throw new LiveEndpointBlockedError(
      'INVALID_URL',
      `Invalid target URL: "${rawUrl}"`,
    );
  }
}
