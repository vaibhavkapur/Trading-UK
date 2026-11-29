import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';
import { annotateQuoteFreshness } from '../src/adapters/broker.js';
import { IgDemoRestAdapter } from '../src/adapters/igDemoRestAdapter.js';
import { OfflineReplayStreamingBridge } from '../src/adapters/lightstreamerBridge.js';
import { OfflineIgBrokerAdapter } from '../src/adapters/offlineAdapter.js';
import { QuoteSnapshotCache } from '../src/adapters/snapshotCache.js';
import { loadConfigFile } from '../src/config/loader.js';
import { FixedClock } from '../src/domain/clock.js';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const projectRoot = path.resolve(__dirname, '..');

describe('Quote freshness & streaming snapshot cache', () => {
  const freshnessCfg = {
    maxQuoteAgeMs: 15_000,
    maxFutureSkewMs: 2_000,
    staleWarningMs: 8_000,
  };

  it('annotates FRESH, STALE_WARNING, STALE, FUTURE_SKEW, and MISSING accurately', () => {
    const now = Date.parse('2026-11-28T10:30:00.000Z');
    expect(annotateQuoteFreshness('2026-11-28T10:29:58.000Z', now, freshnessCfg, 'REST').state).toBe(
      'FRESH',
    );
    expect(annotateQuoteFreshness('2026-11-28T10:29:50.000Z', now, freshnessCfg, 'REST').state).toBe(
      'STALE_WARNING',
    );
    expect(annotateQuoteFreshness('2026-11-28T10:29:30.000Z', now, freshnessCfg, 'REST').state).toBe(
      'STALE',
    );
    expect(annotateQuoteFreshness('2026-11-28T10:30:10.000Z', now, freshnessCfg, 'REST').state).toBe(
      'FUTURE_SKEW',
    );
    expect(annotateQuoteFreshness(null, now, freshnessCfg, 'REST').state).toBe('MISSING');
  });

  it('allows streaming snapshot cache to refresh a stale offline fixture market', async () => {
    const config = loadConfigFile(path.resolve(projectRoot, 'configs/default.offline.json'));
    const clock = new FixedClock('2026-11-28T10:30:00.000Z');
    const cache = new QuoteSnapshotCache(clock, 15_000);
    const bridge = new OfflineReplayStreamingBridge(cache, clock);
    const adapter = new OfflineIgBrokerAdapter({
      fixturesDir: path.resolve(projectRoot, 'fixtures'),
      config,
      clock,
      snapshotCache: cache,
    });

    // Initially Gold fixture is intentionally 95s stale
    const before = await adapter.getMarket('CS.D.USCGC.TODAY.IP');
    expect(before?.freshness.state).toBe('STALE');

    // Subscribe & ingest a fresh streaming update
    bridge.subscribe('CS.D.USCGC.TODAY.IP');
    bridge.ingestFrame({
      epic: 'CS.D.USCGC.TODAY.IP',
      bid: '2642.0',
      offer: '2642.6',
      marketStatus: 'TRADEABLE',
      marketUpdateTimeUtc: '2026-11-28T10:29:59.500Z',
    });

    const after = await adapter.getMarket('CS.D.USCGC.TODAY.IP');
    expect(after?.freshness.state).toBe('FRESH');
    expect(after?.freshness.source).toBe('STREAM_CACHE');
    expect(after?.bid).toBe('2642.0');

    // Advance clock past cache TTL -> falls back to stale fixture
    clock.advanceMs(20_000);
    const expired = await adapter.getMarket('CS.D.USCGC.TODAY.IP');
    expect(expired?.freshness.state).toBe('STALE');
  });
});

describe('IgDemoRestAdapter with mocked IG Demo HTTP transport', () => {
  it('authenticates once, reuses CST/X-SECURITY-TOKEN, fetches markets/sentiment/positions, and confirms deals', async () => {
    const config = loadConfigFile(path.resolve(projectRoot, 'configs/demo-rest.example.json'));
    const clock = new FixedClock('2026-11-28T10:30:00.000Z');
    const calls: string[] = [];

    const mockFetch: typeof fetch = async (input, init) => {
      const url = typeof input === 'string' ? input : input.toString();
      const method = init?.method ?? 'GET';
      calls.push(`${method} ${new URL(url).pathname}`);

      if (url.endsWith('/session')) {
        return new Response(JSON.stringify({ currentAccountId: 'DEMO-ACCT-99' }), {
          status: 200,
          headers: {
            'Content-Type': 'application/json',
            CST: 'mock-cst-secret-token',
            'X-SECURITY-TOKEN': 'mock-xsec-secret-token',
          },
        });
      }

      if (url.includes('/markets?searchTerm=')) {
        return new Response(
          JSON.stringify({
            markets: [
              {
                epic: 'IX.D.FTSE.DAILY.IP',
                instrumentName: 'FTSE 100 Spread Bet',
                instrumentType: 'INDICES',
                expiry: 'DFB',
                marketStatus: 'TRADEABLE',
                bid: 8250.0,
                offer: 8251.0,
                updateTimeUTC: '2026-11-28T10:29:58.000Z',
                streamingPricesAvailable: true,
              },
            ],
          }),
          { status: 200 },
        );
      }

      if (url.endsWith('/clientsentiment/FTSE')) {
        return new Response(
          JSON.stringify({
            marketId: 'FTSE',
            longPositionPercentage: 58,
            shortPositionPercentage: 42,
          }),
          { status: 200 },
        );
      }

      if (url.endsWith('/positions/otc')) {
        return new Response(JSON.stringify({ dealReference: 'DEMO-REF-777' }), { status: 200 });
      }

      if (url.endsWith('/confirms/DEMO-REF-777')) {
        return new Response(
          JSON.stringify({
            dealReference: 'DEMO-REF-777',
            dealId: 'DIAAAA-777',
            epic: 'IX.D.FTSE.DAILY.IP',
            dealStatus: 'ACCEPTED',
            status: 'OPEN',
            reason: 'SUCCESS',
            direction: 'BUY',
            size: 1,
            level: 8251.0,
            stopLevel: 8211.0,
          }),
          { status: 200 },
        );
      }

      return new Response('Not Found', { status: 404 });
    };

    const adapter = new IgDemoRestAdapter({
      config,
      clock,
      fetchImpl: mockFetch,
      env: {
        IG_DEMO_API_KEY: 'demo-key-123',
        IG_DEMO_IDENTIFIER: 'demo-user',
        IG_DEMO_PASSWORD: 'demo-password',
      },
    });

    const markets = await adapter.searchMarkets('FTSE');
    expect(markets).toHaveLength(1);
    expect(markets[0]?.freshness.state).toBe('FRESH');
    expect(markets[0]?.mid).toBe('8250.5');

    const sentiment = await adapter.getSentiment('FTSE');
    expect(sentiment.available).toBe(true);
    expect(sentiment.longPositionPercentage).toBe(58);

    const sub = await adapter.submitDemoPosition({
      epic: 'IX.D.FTSE.DAILY.IP',
      direction: 'BUY',
      size: '1',
      currencyCode: 'GBP',
      expiry: 'DFB',
      orderType: 'MARKET',
      stopDistance: '40',
      guaranteedStop: false,
      forceOpen: true,
      dealReference: 'DEMO-REF-777',
    });
    expect(sub.dealReference).toBe('DEMO-REF-777');

    const conf = await adapter.getDealConfirmation('DEMO-REF-777');
    expect(conf.dealStatus).toBe('ACCEPTED');
    expect(conf.dealId).toBe('DIAAAA-777');

    // Session endpoint was only invoked once (cached across calls)
    expect(calls.filter((c) => c === 'POST /gateway/deal/session')).toHaveLength(1);
  });

  it('redacts leaked session tokens if IG Demo returns an error echoing credentials', async () => {
    const config = loadConfigFile(path.resolve(projectRoot, 'configs/demo-rest.example.json'));
    const clock = new FixedClock('2026-11-28T10:30:00.000Z');
    const mockFetch: typeof fetch = async () =>
      new Response('error CST=secret_cst_token_999 password=my_demo_pass', { status: 403 });

    const adapter = new IgDemoRestAdapter({
      config,
      clock,
      fetchImpl: mockFetch,
      env: {
        IG_DEMO_API_KEY: 'demo-key-123',
        IG_DEMO_IDENTIFIER: 'demo-user',
        IG_DEMO_PASSWORD: 'my_demo_pass',
      },
    });

    await expect(adapter.searchMarkets('FTSE')).rejects.toThrow(/\[REDACTED\]/);
    await expect(adapter.searchMarkets('FTSE')).rejects.not.toThrow(/secret_cst_token_999/);
  });
});
