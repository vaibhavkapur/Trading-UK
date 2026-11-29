import { describe, expect, it, vi } from 'vitest';
import { SimOAuthClient } from '../../src/auth/simOAuth.js';
import { AuthError, LiveEndpointBlockedError } from '../../src/domain/errors.js';
import { FixedClock } from '../../src/domain/types.js';
import { NetworkPolicy } from '../../src/security/networkPolicy.js';
import { REDACTED_VALUE, redactSensitiveData } from '../../src/security/redaction.js';

const SIM_OAUTH_CONFIG = {
  authorizationEndpoint: 'https://sim.logonvalidation.net/authorize',
  tokenEndpoint: 'https://sim.logonvalidation.net/token',
  redirectUri: 'http://localhost:8787/callback',
  clientId: 'test-sim-client',
  tokenExpirySkewSeconds: 60,
};

describe('NetworkPolicy SIM-only enforcement', () => {
  const policy = new NetworkPolicy();

  it('allows Saxo SIM API and SIM OAuth URLs', () => {
    expect(
      policy.assertSimApiUrl('https://gateway.saxobank.com/sim/openapi/port/v1/accounts/me').hostname,
    ).toBe('gateway.saxobank.com');
    expect(
      policy.assertSimOAuthUrl('https://sim.logonvalidation.net/token').hostname,
    ).toBe('sim.logonvalidation.net');
  });

  it('blocks Saxo LIVE API endpoints (gateway.saxobank.com/openapi/*)', () => {
    expect(() =>
      policy.assertSimApiUrl('https://gateway.saxobank.com/openapi/port/v1/accounts/me'),
    ).toThrowError(LiveEndpointBlockedError);

    try {
      policy.assertSimApiUrl('https://gateway.saxobank.com/openapi/trade/v2/orders');
    } catch (err) {
      expect((err as LiveEndpointBlockedError).code).toBe('LIVE_ENDPOINT_BLOCKED');
    }
  });

  it('blocks Saxo LIVE OAuth host and arbitrary third-party hosts', () => {
    expect(() =>
      policy.assertSimOAuthUrl('https://live.logonvalidation.net/token'),
    ).toThrowError(LiveEndpointBlockedError);
    expect(() =>
      policy.assertSimApiUrl('https://evil.example.com/sim/openapi/port/v1/accounts/me'),
    ).toThrowError(LiveEndpointBlockedError);
    expect(() =>
      policy.assertSimApiUrl('http://gateway.saxobank.com/sim/openapi/port/v1/accounts/me'),
    ).toThrowError(LiveEndpointBlockedError);
  });

  it('prevents a SIM token from being used against a live endpoint', async () => {
    const clock = new FixedClock('2026-11-28T10:00:00Z');
    const oauth = new SimOAuthClient({
      config: SIM_OAUTH_CONFIG,
      mode: 'offline-synthetic',
      networkPolicy: policy,
      clock,
    });

    await expect(
      oauth.getAuthHeaderForUrl('https://gateway.saxobank.com/openapi/port/v1/accounts/me'),
    ).rejects.toThrowError(LiveEndpointBlockedError);
  });

  it('rejects non-SIM token environment assertions', () => {
    expect(() =>
      policy.assertSimTokenAllowedForUrl(
        'LIVE',
        'https://gateway.saxobank.com/sim/openapi/port/v1/accounts/me',
      ),
    ).toThrowError(LiveEndpointBlockedError);
  });
});

describe('SimOAuthClient lifecycle and redaction', () => {
  it('generates PKCE authorization request targeting sim.logonvalidation.net', () => {
    const oauth = new SimOAuthClient({
      config: SIM_OAUTH_CONFIG,
      mode: 'sim-oauth',
      initialTokenSet: null,
    });
    const req = oauth.createAuthorizationRequest(['openapi']);
    expect(req.authorizationUrl).toContain('https://sim.logonvalidation.net/authorize?');
    expect(req.codeChallengeMethod).toBe('S256');
    expect(req.codeVerifier.length).toBeGreaterThan(20);
  });

  it('automatically refreshes expired SIM access tokens before returning Authorization header', async () => {
    const clock = new FixedClock('2026-11-28T10:00:00Z');
    const mockFetch = vi.fn(async () =>
      new Response(
        JSON.stringify({
          access_token: 'sim-refreshed-access-token-xyz',
          refresh_token: 'sim-rotated-refresh-token-abc',
          expires_in: 1200,
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      ),
    );

    const oauth = new SimOAuthClient({
      config: SIM_OAUTH_CONFIG,
      mode: 'sim-oauth',
      clock,
      fetchFn: mockFetch as typeof fetch,
      initialTokenSet: {
        environment: 'SIM',
        tokenType: 'Bearer',
        accessToken: 'sim-initial-expired-token',
        refreshToken: 'sim-initial-refresh-token',
        issuedAtUtc: '2026-11-28T09:00:00Z',
        expiresAtUtc: '2026-11-28T09:55:00Z',
      },
    });

    const header = await oauth.getAuthHeaderForUrl(
      'https://gateway.saxobank.com/sim/openapi/port/v1/accounts/me',
    );
    expect(mockFetch).toHaveBeenCalledTimes(1);
    expect(header).toBe('Bearer sim-refreshed-access-token-xyz');
    expect(oauth.getSafeStatus().state).toBe('AUTHENTICATED');
    expect(oauth.getSafeStatus().tokenPreview).toBe(REDACTED_VALUE);
  });

  it('throws AuthError when token is expired and refresh fails', async () => {
    const clock = new FixedClock('2026-11-28T10:00:00Z');
    const mockFetch = vi.fn(async () => new Response('invalid_grant', { status: 400 }));
    const oauth = new SimOAuthClient({
      config: SIM_OAUTH_CONFIG,
      mode: 'sim-oauth',
      clock,
      fetchFn: mockFetch as typeof fetch,
      initialTokenSet: {
        environment: 'SIM',
        tokenType: 'Bearer',
        accessToken: 'expired-token',
        refreshToken: 'revoked-refresh-token',
        issuedAtUtc: '2026-11-28T09:00:00Z',
        expiresAtUtc: '2026-11-28T09:30:00Z',
      },
    });

    await expect(
      oauth.getAuthHeaderForUrl('https://gateway.saxobank.com/sim/openapi/port/v1/accounts/me'),
    ).rejects.toThrowError(AuthError);
  });

  it('never leaks tokens or secrets through JSON serialization or redaction', () => {
    const oauth = new SimOAuthClient({
      config: SIM_OAUTH_CONFIG,
      mode: 'offline-synthetic',
    });
    const serialized = JSON.stringify(oauth);
    expect(serialized).not.toContain('sim-offline-synthetic-access-token');
    expect(serialized).toContain(REDACTED_VALUE);

    const scrubbed = redactSensitiveData({
      accountKey: 'SIM-UK-MULTI-001',
      accessToken: 'secret-token-value',
      signature: 'deadbeef1234',
      header: 'Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abc123def456',
    });
    expect(scrubbed.accessToken).toBe(REDACTED_VALUE);
    expect(scrubbed.signature).toBe(REDACTED_VALUE);
    expect(scrubbed.header).not.toContain('eyJhbGci');
  });
});
