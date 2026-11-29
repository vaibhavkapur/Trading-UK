import util from 'node:util';
import { describe, expect, it } from 'vitest';
import { AuditLogger } from '../src/audit/auditLogger.js';
import { serverConfigSchema } from '../src/config/config.js';
import {
  mapProviderHttpError,
  RateLimitError,
  SecurityControlError,
  UnsupportedOperationError,
} from '../src/errors/providerErrors.js';
import { assertEndpointAllowlisted, QuotaManager } from '../src/quota/quotaManager.js';
import { Redactor, sanitizeUntrustedText } from '../src/security/redactor.js';
import { SecretStore } from '../src/security/secretStore.js';
import { assertDemoBaseUrl, HttpTrading212Transport } from '../src/transport/httpTransport.js';

describe('Security controls, secret redaction, and quota management', () => {
  it('hard-blocks live Trading 212 URLs in config and HTTP transport', () => {
    expect(() => assertDemoBaseUrl('https://live.trading212.com')).toThrow(SecurityControlError);
    expect(() => assertDemoBaseUrl('http://demo.trading212.com')).toThrow(SecurityControlError);
    expect(() => assertDemoBaseUrl('https://evil.example.com')).toThrow(SecurityControlError);
    expect(assertDemoBaseUrl('https://demo.trading212.com')).toBe('https://demo.trading212.com');

    const parseLive = serverConfigSchema.safeParse({
      configVersion: '1.0.0',
      mode: 'external_demo',
      transport: {
        baseUrl: 'https://live.trading212.com',
        fixturesDir: './fixtures',
        requestTimeoutMs: 5000,
        allowExternalDemo: true,
      },
      account: {
        allowedAccountTypesForExecution: ['DEMO_INVEST'],
        defaultCurrency: 'GBP',
        marketTimezone: 'Europe/London',
      },
      limits: {
        maxOrderQuantity: '500',
        maxOrderNotionalGbp: '10000',
        minOrderQuantity: '0.01',
        proposalTtlSeconds: 300,
        maxDataAgeSeconds: 300,
        allowedOrderTypes: ['MARKET'],
        allowFractionalOnLimitOrders: false,
      },
      quota: { safetyBufferRequests: 0, minPollIntervalMs: 2000 },
      audit: {},
    });
    expect(parseLive.success).toBe(false);
  });

  it('rejects non-allowlisted endpoints', () => {
    expect(() =>
      assertEndpointAllowlisted('place_market_order', 'POST', '/api/v0/cfd/orders'),
    ).toThrow(SecurityControlError);
  });

  it('keeps secrets masked in SecretStore and redacts them from errors and audit logs', () => {
    const apiKey = 't212_demo_super_secret_key_998877';
    const approvalSecret = 'approval_hmac_secret_1122334455';
    const redactor = new Redactor();
    const secretStore = new SecretStore({
      overrides: {
        T212_DEMO_API_KEY: apiKey,
        T212_APPROVAL_SIGNING_SECRET: approvalSecret,
      },
      redactor,
    });

    expect(String(secretStore)).toBe('[REDACTED SecretStore]');
    expect(JSON.stringify(secretStore)).toBe('"[REDACTED SecretStore]"');
    expect(util.inspect(secretStore)).not.toContain(apiKey);
    expect(util.inspect(secretStore)).not.toContain(approvalSecret);

    const audit = new AuditLogger({ configVersion: '1.0.0', redactor });
    const entry = audit.record({
      correlationId: 'corr_test',
      actor: 'mcp_client',
      action: 'test_action',
      inputs: {
        Authorization: `Bearer ${apiKey}`,
        nested: { note: `leaked ${approvalSecret} and apiKey=${apiKey}` },
      },
      outcome: 'ERROR',
      errorCode: 'TEST',
      durationMs: 2,
    });

    const serialized = JSON.stringify(entry);
    expect(serialized).not.toContain(apiKey);
    expect(serialized).not.toContain(approvalSecret);
    expect(serialized).toContain('[REDACTED]');
  });

  it('maps HTTP 429, 401, and ISA unsupported errors without leaking secrets', () => {
    const apiKey = 't212_demo_leaked_key_4242';
    const redactor = new Redactor();
    redactor.registerSecret(apiKey);

    const rateErr = mapProviderHttpError(
      {
        status: 429,
        endpointKey: 'account_cash',
        bodyText: `Too many requests for key ${apiKey}`,
        headers: { 'x-ratelimit-reset': String(Math.floor(Date.now() / 1000) + 12) },
      },
      redactor,
    );
    expect(rateErr).toBeInstanceOf(RateLimitError);
    expect(rateErr.retryAfterSeconds).toBeGreaterThanOrEqual(1);
    expect(JSON.stringify(rateErr.toPublicError(redactor))).not.toContain(apiKey);

    const isaErr = mapProviderHttpError(
      {
        status: 403,
        endpointKey: 'place_market_order',
        bodyText: JSON.stringify({
          code: 'ISA_ORDER_UNSUPPORTED',
          message: `ISA accounts cannot submit API orders with ${apiKey}`,
        }),
      },
      redactor,
    );
    expect(isaErr).toBeInstanceOf(UnsupportedOperationError);
    expect(JSON.stringify(isaErr.toPublicError(redactor))).not.toContain(apiKey);

    const authErr = mapProviderHttpError(
      {
        status: 401,
        endpointKey: 'account_info',
        bodyText: `Authorization: ${apiKey} rejected`,
      },
      redactor,
    );
    expect(authErr.code).toBe('PROVIDER_AUTH_FAILED');
    expect(JSON.stringify(authErr.toPublicError(redactor))).not.toContain(apiKey);
  });

  it('tracks per-endpoint quotas, parses x-ratelimit-* headers, and blocks bursts', () => {
    let nowMs = Date.parse('2026-11-28T10:00:00Z');
    const qm = new QuotaManager({ clock: () => new Date(nowMs) });

    // account_cash allows 1 req / 2s
    const first = qm.checkAndConsume('account_cash');
    expect(first.remaining).toBe(0);
    expect(() => qm.checkAndConsume('account_cash')).toThrow(RateLimitError);

    // Advance past 2s window -> allowed again
    nowMs += 2500;
    const second = qm.checkAndConsume('account_cash');
    expect(second.used).toBe(1);

    // Provider headers override local estimate
    const synced = qm.syncFromHeaders('order_history', {
      'x-ratelimit-limit': '6',
      'x-ratelimit-period': '60',
      'x-ratelimit-remaining': '4',
      'x-ratelimit-used': '2',
      'x-ratelimit-reset': String(Math.floor(nowMs / 1000) + 45),
    });
    expect(synced.source).toBe('provider_headers');
    expect(synced.remaining).toBe(4);
    expect(qm.buildPollingGuidance('order_history').streamingSupported).toBe(false);
  });

  it('HTTP demo transport sends auth only to demo host and parses rate-limit headers', async () => {
    const apiKey = 't212_demo_secret_token_abc';
    const redactor = new Redactor();
    const secretStore = new SecretStore({
      overrides: { T212_DEMO_API_KEY: apiKey },
      redactor,
    });
    const quotaManager = new QuotaManager();
    let seenUrl = '';
    let seenAuth = '';

    const mockFetch: typeof fetch = async (input, init) => {
      seenUrl = String(input);
      seenAuth = String((init?.headers as Record<string, string>)?.Authorization ?? '');
      return new Response(
        JSON.stringify({
          free: 5000.25,
          total: 8000.25,
          ppl: 100,
          result: 50,
          invested: 3000,
          pieCash: 0,
          blocked: 0,
        }),
        {
          status: 200,
          headers: {
            'content-type': 'application/json',
            'x-ratelimit-limit': '1',
            'x-ratelimit-period': '2',
            'x-ratelimit-remaining': '0',
            'x-ratelimit-used': '1',
            'x-ratelimit-reset': String(Math.floor(Date.now() / 1000) + 2),
          },
        },
      );
    };

    const transport = new HttpTrading212Transport({
      baseUrl: 'https://demo.trading212.com',
      timeoutMs: 3000,
      secretStore,
      quotaManager,
      fetchImpl: mockFetch,
    });

    const cashRes = await transport.getAccountCash();
    expect(seenUrl).toBe('https://demo.trading212.com/api/v0/equity/account/cash');
    expect(seenAuth).toBe(apiKey);
    expect(cashRes.data.free).toBe('5000.25');
    expect(cashRes.rateLimit.source).toBe('provider_headers');
  });

  it('sanitizes control characters from untrusted external strings', () => {
    expect(sanitizeUntrustedText('Vanguard\u0000\nETF\r\t[Synthetic]')).toBe(
      'Vanguard  ETF  [Synthetic]',
    );
  });
});
