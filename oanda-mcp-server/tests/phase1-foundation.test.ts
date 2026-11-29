import { describe, expect, it } from 'vitest';
import { loadServerConfig, validateServerConfig } from '../src/config.js';
import {
  PracticeTokenAdapter,
  assertPracticeUrl,
  redactSecrets,
} from '../src/domain/security.js';
import { DomainError } from '../src/domain/types.js';
import {
  createPracticeProposalInputSchema,
  getPricesInputSchema,
  getTransactionsInputSchema,
} from '../src/mcp/schemas.js';
import { OandaPracticeHttpTransport, type FetchLike } from '../src/transport/oanda-practice-http.js';
import { DEFAULT_CONFIG_PATH, DEFAULT_OPEN_TIME, createTestHarness } from './helpers.js';

describe('Phase 1: Foundation, schemas, fixture transport, and practice-host enforcement', () => {
  it('loads and validates the default safe practice config without credentials', () => {
    const config = loadServerConfig(DEFAULT_CONFIG_PATH);
    expect(config.mode).toBe('fixture');
    expect(config.environment).toBe('practice');
    expect(config.restBaseUrl).toBe('https://api-fxpractice.oanda.com');
    expect(config.streamBaseUrl).toBe('https://stream-fxpractice.oanda.com');
    expect(config.accountCurrency).toBe('GBP');
  });

  it('rejects live endpoints, non-HTTPS, custom ports, userinfo, and spoofed hosts', () => {
    expect(assertPracticeUrl('https://api-fxpractice.oanda.com/v3/accounts', 'rest').hostname).toBe(
      'api-fxpractice.oanda.com',
    );
    expect(
      assertPracticeUrl('https://stream-fxpractice.oanda.com/v3/accounts/1/pricing/stream', 'stream')
        .hostname,
    ).toBe('stream-fxpractice.oanda.com');

    const badCases: Array<[string, 'rest' | 'stream', string]> = [
      ['https://api-fxtrade.oanda.com/v3/accounts', 'rest', 'LIVE_ENDPOINT_FORBIDDEN'],
      ['https://stream-fxtrade.oanda.com/v3/accounts', 'stream', 'LIVE_ENDPOINT_FORBIDDEN'],
      ['http://api-fxpractice.oanda.com/v3/accounts', 'rest', 'PRACTICE_HOST_VIOLATION'],
      ['https://user:pass@api-fxpractice.oanda.com/v3/accounts', 'rest', 'PRACTICE_HOST_VIOLATION'],
      ['https://api-fxpractice.oanda.com:8443/v3/accounts', 'rest', 'PRACTICE_HOST_VIOLATION'],
      ['https://api-fxpractice.oanda.com.evil.example/v3/accounts', 'rest', 'PRACTICE_HOST_VIOLATION'],
      ['https://stream-fxpractice.oanda.com/v3/accounts', 'rest', 'PRACTICE_HOST_VIOLATION'],
      ['https://api-fxpractice.oanda.com/v3/accounts', 'stream', 'PRACTICE_HOST_VIOLATION'],
    ];

    for (const [url, kind, expectedCode] of badCases) {
      try {
        assertPracticeUrl(url, kind);
        expect.fail(`Expected ${url} (${kind}) to throw ${expectedCode}`);
      } catch (err) {
        expect(err).toBeInstanceOf(DomainError);
        expect((err as DomainError).code).toBe(expectedCode);
      }
    }
  });

  it('rejects config JSON containing live environment or embedded credentials', () => {
    const base = loadServerConfig(DEFAULT_CONFIG_PATH);

    expect(() =>
      validateServerConfig({
        ...base,
        environment: 'live',
      }),
    ).toThrowError(DomainError);

    expect(() =>
      validateServerConfig({
        ...base,
        restBaseUrl: 'https://api-fxtrade.oanda.com',
      }),
    ).toThrowError(/Live OANDA endpoint/);

    expect(() =>
      validateServerConfig({
        ...base,
        apiKey: 'should-not-be-in-config',
      }),
    ).toThrowError(DomainError);
  });

  it('validates MCP tool input schemas strictly and rejects invalid shapes', () => {
    expect(
      getPricesInputSchema.safeParse({ instruments: ['GBP_USD', 'EUR_GBP'] }).success,
    ).toBe(true);
    expect(getPricesInputSchema.safeParse({ instruments: ['GBPUSD'] }).success).toBe(false);
    expect(getPricesInputSchema.safeParse({ instruments: [] }).success).toBe(false);
    expect(
      getPricesInputSchema.safeParse({ instruments: ['GBP_USD'], unexpectedField: true }).success,
    ).toBe(false);

    expect(
      createPracticeProposalInputSchema.safeParse({
        intent: 'PRACTICE_DEMO',
        instrument: 'GBP_USD',
        side: 'BUY',
        units: '2000',
        orderType: 'MARKET',
      }).success,
    ).toBe(true);

    expect(
      createPracticeProposalInputSchema.safeParse({
        intent: 'LIVE_ORDER',
        instrument: 'GBP_USD',
        side: 'BUY',
        units: '2000',
      }).success,
    ).toBe(false);

    expect(
      createPracticeProposalInputSchema.safeParse({
        intent: 'PRACTICE_DEMO',
        instrument: 'GBP_USD',
        side: 'BUY',
        units: '1e3',
      }).success,
    ).toBe(false);

    expect(
      getTransactionsInputSchema.safeParse({ sinceTransactionID: 'abc' }).success,
    ).toBe(false);
  });

  it('keeps practice tokens out of serialization and redacts credentials in logs/errors', () => {
    const syntheticToken = '0123456789abcdef0123456789abcdef-fedcba9876543210fedcba9876543210';
    const adapter = new PracticeTokenAdapter('OANDA_PRACTICE_TOKEN', {
      OANDA_PRACTICE_TOKEN: syntheticToken,
    });

    expect(adapter.hasToken()).toBe(true);
    expect(adapter.getAuthorizationHeader()).toBe(`Bearer ${syntheticToken}`);
    expect(JSON.stringify(adapter)).not.toContain(syntheticToken);
    expect(JSON.stringify(adapter)).toContain('[REDACTED]');

    const leaked = `Failed with Authorization: Bearer ${syntheticToken} and token=${syntheticToken}`;
    const cleaned = redactSecrets(leaked, [syntheticToken]);
    expect(cleaned).not.toContain(syntheticToken);
    expect(cleaned).toContain('[REDACTED]');

    const emptyAdapter = new PracticeTokenAdapter('OANDA_PRACTICE_TOKEN', {});
    expect(() => emptyAdapter.getAuthorizationHeader()).toThrowError(DomainError);
  });

  it('serves instruments offline from FixtureTransport and streams NDJSON in OandaPracticeHttpTransport', async () => {
    const harness = createTestHarness();
    const res = await harness.app.listInstruments({ currencyFilter: 'GBP' });
    const data = res.data as { instruments: Array<{ name: string }> };
    expect(data.instruments.map((i) => i.name).sort()).toEqual(['EUR_GBP', 'GBP_JPY', 'GBP_USD']);

    // Verify practice HTTP transport refuses live URLs and parses NDJSON pricing streams offline
    const tokenAdapter = new PracticeTokenAdapter('OANDA_PRACTICE_TOKEN', {
      OANDA_PRACTICE_TOKEN: 'demo-token-for-unit-test-only',
    });

    expect(
      () =>
        new OandaPracticeHttpTransport({
          restBaseUrl: 'https://api-fxtrade.oanda.com',
          streamBaseUrl: 'https://stream-fxpractice.oanda.com',
          accountId: '101-004-0000000-001',
          tokenAdapter,
          quoteMaxAgeMs: 30_000,
        }),
    ).toThrowError(/Live OANDA endpoint/);

    const encoder = new TextEncoder();
    const ndjsonPayload = [
      JSON.stringify({
        type: 'PRICE',
        instrument: 'GBP_USD',
        time: '2026-11-26T10:29:59.000Z',
        tradeable: true,
        status: 'tradeable',
        bids: [{ price: '1.27410' }],
        asks: [{ price: '1.27430' }],
      }),
      JSON.stringify({ type: 'HEARTBEAT', time: '2026-11-26T10:30:00.000Z' }),
    ].join('\n') + '\n';

    const mockFetch: FetchLike = async () => ({
      ok: true,
      status: 200,
      statusText: 'OK',
      json: async () => ({}),
      text: async () => '',
      body: new ReadableStream<Uint8Array>({
        start(controller) {
          controller.enqueue(encoder.encode(ndjsonPayload));
          controller.close();
        },
      }),
    });

    const httpTransport = new OandaPracticeHttpTransport({
      restBaseUrl: 'https://api-fxpractice.oanda.com',
      streamBaseUrl: 'https://stream-fxpractice.oanda.com',
      accountId: '101-004-0000000-001',
      tokenAdapter,
      quoteMaxAgeMs: 30_000,
      clock: () => DEFAULT_OPEN_TIME,
      fetchFn: mockFetch,
    });

    const streamed = [];
    for await (const quote of httpTransport.streamPrices(['GBP_USD'])) {
      streamed.push(quote);
    }
    expect(streamed).toHaveLength(1);
    expect(streamed[0]?.instrument).toBe('GBP_USD');
    expect(streamed[0]?.spreadPips).toBe('2.0');
    expect(streamed[0]?.source).toBe('practice-stream');
  });
});
