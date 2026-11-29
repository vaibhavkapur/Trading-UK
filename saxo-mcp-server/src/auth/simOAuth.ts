import { createHash, randomBytes } from 'node:crypto';
import type { OAuthConfig } from '../config/schema.js';
import { AuthError } from '../domain/errors.js';
import type { Clock, SaxoEnvironment } from '../domain/types.js';
import { SystemClock } from '../domain/types.js';
import { NetworkPolicy } from '../security/networkPolicy.js';
import { REDACTED_VALUE } from '../security/redaction.js';

export interface SimTokenSet {
  readonly environment: SaxoEnvironment;
  readonly tokenType: 'Bearer';
  readonly accessToken: string;
  readonly refreshToken?: string;
  readonly issuedAtUtc: string;
  readonly expiresAtUtc: string;
  readonly refreshTokenExpiresAtUtc?: string;
  readonly scope?: string;
}

export interface SafeAuthStatus {
  mode: 'offline-synthetic' | 'sim-oauth';
  environment: SaxoEnvironment;
  state: 'AUTHENTICATED' | 'EXPIRING_SOON' | 'EXPIRED' | 'UNAUTHENTICATED';
  hasRefreshToken: boolean;
  expiresAtUtc: string | null;
  secondsRemaining: number | null;
  tokenEndpoint: string;
  authorizationEndpoint: string;
  tokenPreview: string;
}

export interface PkceChallenge {
  codeVerifier: string;
  codeChallenge: string;
  codeChallengeMethod: 'S256';
  state: string;
  authorizationUrl: string;
}

export type FetchLike = typeof fetch;

/**
 * Saxo SIM OAuth 2.0 client with PKCE support, expiry/refresh handling,
 * secret redaction, and strict SIM-host enforcement via NetworkPolicy.
 */
export class SimOAuthClient {
  private readonly config: OAuthConfig;
  private readonly networkPolicy: NetworkPolicy;
  private readonly clock: Clock;
  private readonly fetchFn: FetchLike;
  private readonly mode: 'offline-synthetic' | 'sim-oauth';
  private readonly clientId: string;
  private readonly clientSecret?: string;
  private tokenSet: SimTokenSet | null = null;

  public constructor(options: {
    config: OAuthConfig;
    mode: 'offline-synthetic' | 'sim-oauth';
    networkPolicy?: NetworkPolicy;
    clock?: Clock;
    fetchFn?: FetchLike;
    initialTokenSet?: SimTokenSet | null;
    env?: Record<string, string | undefined>;
  }) {
    this.config = options.config;
    this.mode = options.mode;
    this.networkPolicy = options.networkPolicy ?? new NetworkPolicy();
    this.clock = options.clock ?? new SystemClock();
    this.fetchFn = options.fetchFn ?? fetch;

    // Validate OAuth endpoints are SIM-only at construction time
    this.networkPolicy.assertSimOAuthUrl(this.config.authorizationEndpoint);
    this.networkPolicy.assertSimOAuthUrl(this.config.tokenEndpoint);

    const env = options.env ?? process.env;
    this.clientId =
      this.config.clientId ??
      (this.config.clientIdEnvVar ? env[this.config.clientIdEnvVar] : undefined) ??
      'sim-unconfigured-client';
    this.clientSecret = this.config.clientSecretEnvVar
      ? env[this.config.clientSecretEnvVar]
      : undefined;

    if (options.initialTokenSet !== undefined) {
      this.tokenSet = options.initialTokenSet;
    } else if (this.mode === 'offline-synthetic') {
      const now = this.clock.now();
      this.tokenSet = {
        environment: 'SIM',
        tokenType: 'Bearer',
        accessToken: 'sim-offline-synthetic-access-token',
        refreshToken: 'sim-offline-synthetic-refresh-token',
        issuedAtUtc: now.toISOString(),
        expiresAtUtc: new Date(now.getTime() + 20 * 60 * 1000).toISOString(),
        refreshTokenExpiresAtUtc: new Date(now.getTime() + 60 * 60 * 1000).toISOString(),
        scope: 'openapi:sim:read openapi:sim:trade-demo',
      };
    } else if (this.config.accessTokenEnvVar && env[this.config.accessTokenEnvVar]) {
      const now = this.clock.now();
      this.tokenSet = {
        environment: 'SIM',
        tokenType: 'Bearer',
        accessToken: env[this.config.accessTokenEnvVar]!,
        refreshToken: this.config.refreshTokenEnvVar
          ? env[this.config.refreshTokenEnvVar]
          : undefined,
        issuedAtUtc: now.toISOString(),
        expiresAtUtc: new Date(now.getTime() + 20 * 60 * 1000).toISOString(),
      };
    }
  }

  public createAuthorizationRequest(scopes: string[] = ['openapi']): PkceChallenge {
    const authUrl = this.networkPolicy.assertSimOAuthUrl(this.config.authorizationEndpoint);
    const codeVerifier = randomBytes(32).toString('base64url');
    const codeChallenge = createHash('sha256').update(codeVerifier).digest('base64url');
    const state = randomBytes(16).toString('hex');

    authUrl.searchParams.set('response_type', 'code');
    authUrl.searchParams.set('client_id', this.clientId);
    authUrl.searchParams.set('redirect_uri', this.config.redirectUri);
    authUrl.searchParams.set('state', state);
    authUrl.searchParams.set('code_challenge', codeChallenge);
    authUrl.searchParams.set('code_challenge_method', 'S256');
    if (scopes.length > 0) {
      authUrl.searchParams.set('scope', scopes.join(' '));
    }

    return {
      codeVerifier,
      codeChallenge,
      codeChallengeMethod: 'S256',
      state,
      authorizationUrl: authUrl.toString(),
    };
  }

  public setTokenSet(token: SimTokenSet | null): void {
    if (token !== null && token.environment !== 'SIM') {
      throw new AuthError(
        'NON_SIM_TOKEN_REJECTED',
        `Refused to store token with non-SIM environment "${String(token.environment)}".`,
      );
    }
    this.tokenSet = token;
  }

  public isExpired(skewSeconds = this.config.tokenExpirySkewSeconds): boolean {
    if (!this.tokenSet) return true;
    const expiresMs = Date.parse(this.tokenSet.expiresAtUtc);
    const nowMs = this.clock.now().getTime();
    return nowMs + skewSeconds * 1000 >= expiresMs;
  }

  public async exchangeAuthorizationCode(
    code: string,
    codeVerifier: string,
  ): Promise<SafeAuthStatus> {
    const tokenUrl = this.networkPolicy.assertSimOAuthUrl(this.config.tokenEndpoint);
    const body = new URLSearchParams({
      grant_type: 'authorization_code',
      code,
      redirect_uri: this.config.redirectUri,
      client_id: this.clientId,
      code_verifier: codeVerifier,
    });
    if (this.clientSecret) {
      body.set('client_secret', this.clientSecret);
    }

    const response = await this.fetchFn(tokenUrl.toString(), {
      method: 'POST',
      headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
      body: body.toString(),
    });

    if (!response.ok) {
      throw new AuthError(
        'OAUTH_CODE_EXCHANGE_FAILED',
        `Saxo SIM OAuth code exchange failed with HTTP ${response.status}.`,
        { retryable: response.status >= 500, details: { status: response.status } },
      );
    }

    const payload = (await response.json()) as {
      access_token?: string;
      refresh_token?: string;
      expires_in?: number;
      refresh_token_expires_in?: number;
      scope?: string;
    };

    if (!payload.access_token || typeof payload.expires_in !== 'number') {
      throw new AuthError(
        'OAUTH_INVALID_TOKEN_RESPONSE',
        'Saxo SIM OAuth token endpoint returned an incomplete token payload.',
      );
    }

    const now = this.clock.now();
    this.tokenSet = {
      environment: 'SIM',
      tokenType: 'Bearer',
      accessToken: payload.access_token,
      refreshToken: payload.refresh_token,
      issuedAtUtc: now.toISOString(),
      expiresAtUtc: new Date(now.getTime() + payload.expires_in * 1000).toISOString(),
      refreshTokenExpiresAtUtc:
        typeof payload.refresh_token_expires_in === 'number'
          ? new Date(now.getTime() + payload.refresh_token_expires_in * 1000).toISOString()
          : undefined,
      scope: payload.scope,
    };

    return this.getSafeStatus();
  }

  public async refreshAccessToken(): Promise<SafeAuthStatus> {
    if (!this.tokenSet?.refreshToken) {
      throw new AuthError(
        'OAUTH_REFRESH_UNAVAILABLE',
        'Cannot refresh Saxo SIM token because no refresh_token is available. Re-authenticate via SIM OAuth PKCE flow.',
      );
    }

    if (this.tokenSet.refreshTokenExpiresAtUtc) {
      const refreshExpMs = Date.parse(this.tokenSet.refreshTokenExpiresAtUtc);
      if (this.clock.now().getTime() >= refreshExpMs) {
        throw new AuthError(
          'OAUTH_REFRESH_TOKEN_EXPIRED',
          'Saxo SIM refresh_token has expired. Re-authenticate via SIM OAuth PKCE flow.',
        );
      }
    }

    if (this.mode === 'offline-synthetic') {
      const now = this.clock.now();
      this.tokenSet = {
        ...this.tokenSet,
        accessToken: `sim-offline-synthetic-refreshed-${now.getTime()}`,
        issuedAtUtc: now.toISOString(),
        expiresAtUtc: new Date(now.getTime() + 20 * 60 * 1000).toISOString(),
      };
      return this.getSafeStatus();
    }

    const tokenUrl = this.networkPolicy.assertSimOAuthUrl(this.config.tokenEndpoint);
    const body = new URLSearchParams({
      grant_type: 'refresh_token',
      refresh_token: this.tokenSet.refreshToken,
      client_id: this.clientId,
    });
    if (this.clientSecret) {
      body.set('client_secret', this.clientSecret);
    }

    const response = await this.fetchFn(tokenUrl.toString(), {
      method: 'POST',
      headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
      body: body.toString(),
    });

    if (!response.ok) {
      throw new AuthError(
        'OAUTH_REFRESH_FAILED',
        `Saxo SIM token refresh failed with HTTP ${response.status}. Follow token reconnect runbook.`,
        { retryable: response.status >= 500, details: { status: response.status } },
      );
    }

    const payload = (await response.json()) as {
      access_token?: string;
      refresh_token?: string;
      expires_in?: number;
      refresh_token_expires_in?: number;
      scope?: string;
    };

    if (!payload.access_token || typeof payload.expires_in !== 'number') {
      throw new AuthError(
        'OAUTH_INVALID_TOKEN_RESPONSE',
        'Saxo SIM OAuth refresh returned an incomplete token payload.',
      );
    }

    const now = this.clock.now();
    this.tokenSet = {
      environment: 'SIM',
      tokenType: 'Bearer',
      accessToken: payload.access_token,
      refreshToken: payload.refresh_token ?? this.tokenSet.refreshToken,
      issuedAtUtc: now.toISOString(),
      expiresAtUtc: new Date(now.getTime() + payload.expires_in * 1000).toISOString(),
      refreshTokenExpiresAtUtc:
        typeof payload.refresh_token_expires_in === 'number'
          ? new Date(now.getTime() + payload.refresh_token_expires_in * 1000).toISOString()
          : this.tokenSet.refreshTokenExpiresAtUtc,
      scope: payload.scope ?? this.tokenSet.scope,
    };

    return this.getSafeStatus();
  }

  /**
   * Returns a Bearer Authorization header ONLY for verified Saxo SIM URLs.
   * Refuses to attach a SIM token to any live or non-allowlisted URL.
   */
  public async getAuthHeaderForUrl(targetUrl: string): Promise<string> {
    if (!this.tokenSet) {
      // Still enforce network policy first so live host attempts fail with LIVE_ENDPOINT_BLOCKED
      this.networkPolicy.assertSimApiUrl(targetUrl);
      throw new AuthError(
        'TOKEN_MISSING',
        'No Saxo SIM OAuth token is loaded. Authenticate against sim.logonvalidation.net first.',
      );
    }

    // Defense in depth: verify both token environment and target URL are SIM-only
    this.networkPolicy.assertSimTokenAllowedForUrl(this.tokenSet.environment, targetUrl);

    if (this.isExpired()) {
      if (this.tokenSet.refreshToken) {
        await this.refreshAccessToken();
      } else {
        throw new AuthError(
          'TOKEN_EXPIRED',
          'Saxo SIM access token has expired and no refresh token is available.',
        );
      }
    }

    return `Bearer ${this.tokenSet.accessToken}`;
  }

  public getSafeStatus(): SafeAuthStatus {
    if (!this.tokenSet) {
      return {
        mode: this.mode,
        environment: 'SIM',
        state: 'UNAUTHENTICATED',
        hasRefreshToken: false,
        expiresAtUtc: null,
        secondsRemaining: null,
        tokenEndpoint: this.config.tokenEndpoint,
        authorizationEndpoint: this.config.authorizationEndpoint,
        tokenPreview: 'NONE',
      };
    }

    const nowMs = this.clock.now().getTime();
    const expMs = Date.parse(this.tokenSet.expiresAtUtc);
    const secondsRemaining = Math.floor((expMs - nowMs) / 1000);

    let state: SafeAuthStatus['state'] = 'AUTHENTICATED';
    if (secondsRemaining <= 0) {
      state = 'EXPIRED';
    } else if (secondsRemaining <= this.config.tokenExpirySkewSeconds) {
      state = 'EXPIRING_SOON';
    }

    return {
      mode: this.mode,
      environment: this.tokenSet.environment,
      state,
      hasRefreshToken: Boolean(this.tokenSet.refreshToken),
      expiresAtUtc: this.tokenSet.expiresAtUtc,
      secondsRemaining,
      tokenEndpoint: this.config.tokenEndpoint,
      authorizationEndpoint: this.config.authorizationEndpoint,
      tokenPreview: REDACTED_VALUE,
    };
  }

  public toJSON(): SafeAuthStatus {
    return this.getSafeStatus();
  }
}
