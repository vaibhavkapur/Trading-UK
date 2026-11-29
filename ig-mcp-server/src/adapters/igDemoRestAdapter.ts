import type { AppConfig } from '../config/loader.js';
import type { Clock } from '../domain/clock.js';
import type {
  AccountSummary,
  BrokerDealSubmission,
  ClientSentimentResult,
  DealConfirmation,
  InstrumentType,
  MarketDetails,
  MarketStatus,
  MarketSummary,
  PositionRecord,
  PositionsSnapshot,
  ProductType,
} from '../domain/types.js';
import {
  assertDemoOnlyBaseUrl,
  redactText,
  sanitizeUntrustedText,
} from '../security/sanitize.js';
import {
  annotateQuoteFreshness,
  computeMidAndSpread,
  type BrokerDealRequest,
  type IgBrokerAdapter,
} from './broker.js';
import { buildPositionsSnapshot } from './offlineAdapter.js';
import type { QuoteSnapshotCache } from './snapshotCache.js';

export interface IgSessionTokens {
  cst: string;
  securityToken: string;
  accountId: string;
  authenticatedAtMs: number;
  expiresAtMs: number;
}

export interface IgDemoRestOptions {
  config: AppConfig;
  clock: Clock;
  snapshotCache?: QuoteSnapshotCache;
  fetchImpl?: typeof fetch;
  env?: NodeJS.ProcessEnv;
}

interface RawIgMarketSearchItem {
  epic: string;
  instrumentName?: string;
  instrumentType?: string;
  expiry?: string;
  marketStatus?: string;
  bid?: number | null;
  offer?: number | null;
  netChange?: number | null;
  percentageChange?: number | null;
  updateTimeUTC?: string | null;
  streamingPricesAvailable?: boolean;
}

interface RawIgMarketDetailResponse {
  instrument: {
    epic: string;
    marketId?: string;
    name?: string;
    type?: string;
    expiry?: string;
    lotSize?: number;
    contractSize?: string;
    valueOfOnePip?: string;
    marginFactor?: number;
    marginFactorUnit?: 'PERCENTAGE' | 'POINTS';
    currencies?: Array<{ code?: string; isDefault?: boolean }>;
  };
  dealingRules: {
    minDealSize?: { value?: number };
    minNormalStopOrLimitDistance?: { value?: number; unit?: 'POINTS' | 'PERCENTAGE' };
    minControlledRiskStopDistance?: { value?: number; unit?: 'POINTS' | 'PERCENTAGE' };
    maxStopOrLimitDistance?: { value?: number; unit?: 'POINTS' | 'PERCENTAGE' };
    minStepDistance?: { value?: number };
    marketOrderPreference?: string;
  };
  snapshot: {
    marketStatus?: string;
    bid?: number | null;
    offer?: number | null;
    high?: number | null;
    low?: number | null;
    netChange?: number | null;
    percentageChange?: number | null;
    scalingFactor?: number;
    updateTime?: string | null;
  };
}

function normalizeMarketStatus(raw?: string): MarketStatus {
  const allowed: MarketStatus[] = [
    'TRADEABLE',
    'CLOSED',
    'OFFLINE',
    'SUSPENDED',
    'EDITS_ONLY',
    'ON_AUCTION',
    'ON_AUCTION_NO_EDITS',
  ];
  return allowed.includes(raw as MarketStatus) ? (raw as MarketStatus) : 'OFFLINE';
}

function normalizeInstrumentType(raw?: string): InstrumentType {
  const allowed: InstrumentType[] = [
    'INDICES',
    'CURRENCIES',
    'SHARES',
    'COMMODITIES',
    'RATES',
    'OPT_INDICES',
  ];
  return allowed.includes(raw as InstrumentType) ? (raw as InstrumentType) : 'UNKNOWN';
}

function inferProductType(expiry: string, instrumentName: string): ProductType {
  if (expiry === 'DFB' || /spread\s*bet/i.test(instrumentName)) {
    return 'SPREADBET';
  }
  return 'CFD';
}

function normalizeIgTimestamp(raw: string | null | undefined, fallbackIso: string): string | null {
  if (!raw) {
    return null;
  }
  // Full ISO timestamp
  if (/^\d{4}-\d{2}-\d{2}T/.test(raw)) {
    const parsed = Date.parse(raw);
    return Number.isNaN(parsed) ? null : new Date(parsed).toISOString();
  }
  // IG often returns HH:MM:SS UTC on snapshot.updateTime; anchor to current UTC date
  if (/^\d{2}:\d{2}:\d{2}$/.test(raw)) {
    const datePart = fallbackIso.slice(0, 10);
    const candidate = `${datePart}T${raw}.000Z`;
    return Number.isNaN(Date.parse(candidate)) ? null : candidate;
  }
  return null;
}

/**
 * Authorised IG Demo REST API adapter.
 *
 * Security invariants:
 * - Hard-blocks any live IG endpoint (api.ig.com) at construction AND per-request.
 * - Reads demo credentials exclusively from configured environment variables.
 * - Never leaks CST, X-SECURITY-TOKEN, X-IG-API-KEY, or passwords in errors/logs.
 * - Enforces simple client-side rate limiting and request timeouts.
 */
export class IgDemoRestAdapter implements IgBrokerAdapter {
  public readonly adapterName = 'ig-demo-rest-adapter';
  public readonly environment = 'IG_DEMO_REST' as const;

  private readonly config: AppConfig;
  private readonly baseUrl: string;
  private readonly clock: Clock;
  private readonly snapshotCache?: QuoteSnapshotCache;
  private readonly fetchImpl: typeof fetch;
  private readonly env: NodeJS.ProcessEnv;
  private session: IgSessionTokens | null = null;
  private readonly requestTimestampsMs: number[] = [];

  public constructor(options: IgDemoRestOptions) {
    if (!options.config.demoRest) {
      throw new Error('IgDemoRestAdapter requires config.demoRest to be defined.');
    }
    const validatedUrl = assertDemoOnlyBaseUrl(options.config.demoRest.baseUrl);
    this.baseUrl = validatedUrl.toString().replace(/\/+$/, '');
    this.config = options.config;
    this.clock = options.clock;
    this.snapshotCache = options.snapshotCache;
    this.fetchImpl = options.fetchImpl ?? fetch;
    this.env = options.env ?? process.env;
  }

  private getCredentials(): { apiKey: string; identifier: string; password: string } {
    const restCfg = this.config.demoRest!;
    const apiKey = this.env[restCfg.apiKeyEnvVar];
    const identifier = this.env[restCfg.identifierEnvVar];
    const password = this.env[restCfg.passwordEnvVar];

    if (!apiKey || !identifier || !password) {
      throw new Error(
        `Missing IG Demo credentials in environment (${restCfg.apiKeyEnvVar}, ${restCfg.identifierEnvVar}, ${restCfg.passwordEnvVar}). Never place secrets in config or prompts.`,
      );
    }

    return { apiKey, identifier, password };
  }

  private enforceRateLimit(): void {
    const now = this.clock.nowMs();
    const windowStart = now - 60_000;
    while (this.requestTimestampsMs.length > 0 && (this.requestTimestampsMs[0] ?? 0) < windowStart) {
      this.requestTimestampsMs.shift();
    }
    const maxRpm = this.config.demoRest!.maxRequestsPerMinute;
    if (this.requestTimestampsMs.length >= maxRpm) {
      throw new Error(`IG Demo REST client rate limit reached (${maxRpm} requests/min).`);
    }
    this.requestTimestampsMs.push(now);
  }

  private async ensureSession(): Promise<IgSessionTokens> {
    const now = this.clock.nowMs();
    if (this.session && now < this.session.expiresAtMs - 30_000) {
      return this.session;
    }

    const { apiKey, identifier, password } = this.getCredentials();
    const url = `${this.baseUrl}/session`;
    assertDemoOnlyBaseUrl(url);
    this.enforceRateLimit();

    const response = await this.fetchWithTimeout(url, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json; charset=UTF-8',
        Accept: 'application/json; charset=UTF-8',
        'X-IG-API-KEY': apiKey,
        Version: '2',
      },
      body: JSON.stringify({ identifier, password }),
    });

    if (!response.ok) {
      const bodyText = redactText(await response.text());
      throw new Error(`IG Demo session authentication failed (HTTP ${response.status}): ${bodyText}`);
    }

    const cst = response.headers.get('CST') ?? response.headers.get('cst');
    const securityToken =
      response.headers.get('X-SECURITY-TOKEN') ?? response.headers.get('x-security-token');
    if (!cst || !securityToken) {
      throw new Error('IG Demo session response omitted required CST or X-SECURITY-TOKEN headers.');
    }

    const payload = (await response.json()) as { currentAccountId?: string };
    const accountId =
      this.env[this.config.demoRest!.accountIdEnvVar] ?? payload.currentAccountId ?? 'IG-DEMO';

    // IG v2 session tokens typically remain valid up to 6 hours; refresh conservatively at 50m.
    this.session = {
      cst,
      securityToken,
      accountId,
      authenticatedAtMs: now,
      expiresAtMs: now + 50 * 60 * 1000,
    };
    return this.session;
  }

  private async fetchWithTimeout(url: string, init: RequestInit): Promise<Response> {
    const timeoutMs = this.config.demoRest!.requestTimeoutMs;
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    try {
      return await this.fetchImpl(url, { ...init, signal: controller.signal });
    } finally {
      clearTimeout(timer);
    }
  }

  private async requestJson<T>(
    endpointPath: string,
    options: { method?: 'GET' | 'POST'; version: string; body?: unknown },
  ): Promise<T> {
    const session = await this.ensureSession();
    const { apiKey } = this.getCredentials();
    const url = `${this.baseUrl}${endpointPath}`;
    assertDemoOnlyBaseUrl(url);
    this.enforceRateLimit();

    const response = await this.fetchWithTimeout(url, {
      method: options.method ?? 'GET',
      headers: {
        'Content-Type': 'application/json; charset=UTF-8',
        Accept: 'application/json; charset=UTF-8',
        'X-IG-API-KEY': apiKey,
        CST: session.cst,
        'X-SECURITY-TOKEN': session.securityToken,
        Version: options.version,
      },
      body: options.body !== undefined ? JSON.stringify(options.body) : undefined,
    });

    if (response.status === 401) {
      this.session = null;
      throw new Error('IG Demo session expired or unauthorized (HTTP 401).');
    }

    if (!response.ok) {
      const bodyText = redactText(await response.text());
      throw new Error(`IG Demo REST error on ${endpointPath} (HTTP ${response.status}): ${bodyText}`);
    }

    return (await response.json()) as T;
  }

  public async searchMarkets(searchTerm: string, limit = 20): Promise<MarketSummary[]> {
    const encoded = encodeURIComponent(searchTerm.trim());
    const data = await this.requestJson<{ markets?: RawIgMarketSearchItem[] }>(
      `/markets?searchTerm=${encoded}`,
      { version: '1' },
    );

    const nowMs = this.clock.nowMs();
    const nowIso = new Date(nowMs).toISOString();
    const items = (data.markets ?? []).slice(0, limit);

    return items.map((item) => {
      const cached = this.snapshotCache?.get(item.epic) ?? null;
      const bid = cached ? cached.bid : item.bid != null ? String(item.bid) : null;
      const offer = cached ? cached.offer : item.offer != null ? String(item.offer) : null;
      const marketStatus = cached ? cached.marketStatus : normalizeMarketStatus(item.marketStatus);
      const quoteTimestampUtc = cached
        ? cached.marketUpdateTimeUtc
        : normalizeIgTimestamp(item.updateTimeUTC, nowIso);
      const freshness = annotateQuoteFreshness(
        quoteTimestampUtc,
        nowMs,
        this.config.quoteFreshness,
        cached ? 'STREAM_CACHE' : 'REST',
      );
      const { mid, spread } = computeMidAndSpread(bid, offer);
      const cleanName = sanitizeUntrustedText(item.instrumentName ?? item.epic);
      const expiry = item.expiry ?? '-';

      return {
        epic: item.epic,
        marketId: item.epic,
        instrumentName: cleanName,
        instrumentType: normalizeInstrumentType(item.instrumentType),
        productType: inferProductType(expiry, cleanName),
        expiry,
        currencyCode: this.config.accountCurrency,
        marketStatus,
        bid,
        offer,
        mid,
        spread,
        netChange: item.netChange != null ? String(item.netChange) : null,
        percentageChange: item.percentageChange != null ? String(item.percentageChange) : null,
        updateTimeUtc: quoteTimestampUtc,
        freshness,
        streamingPricesAvailable: Boolean(item.streamingPricesAvailable),
      };
    });
  }

  public async getMarket(epic: string): Promise<MarketDetails | null> {
    const encoded = encodeURIComponent(epic);
    let data: RawIgMarketDetailResponse;
    try {
      data = await this.requestJson<RawIgMarketDetailResponse>(`/markets/${encoded}`, {
        version: '3',
      });
    } catch (err) {
      if (err instanceof Error && err.message.includes('HTTP 404')) {
        return null;
      }
      throw err;
    }

    const nowMs = this.clock.nowMs();
    const nowIso = new Date(nowMs).toISOString();
    const cached = this.snapshotCache?.get(epic) ?? null;

    const bid = cached ? cached.bid : data.snapshot.bid != null ? String(data.snapshot.bid) : null;
    const offer = cached
      ? cached.offer
      : data.snapshot.offer != null
        ? String(data.snapshot.offer)
        : null;
    const marketStatus = cached
      ? cached.marketStatus
      : normalizeMarketStatus(data.snapshot.marketStatus);
    const quoteTimestampUtc = cached
      ? cached.marketUpdateTimeUtc
      : normalizeIgTimestamp(data.snapshot.updateTime, nowIso);
    const freshness = annotateQuoteFreshness(
      quoteTimestampUtc,
      nowMs,
      this.config.quoteFreshness,
      cached ? 'STREAM_CACHE' : 'REST',
    );
    const { mid, spread } = computeMidAndSpread(bid, offer);

    const cleanName = sanitizeUntrustedText(data.instrument.name ?? epic);
    const expiry = data.instrument.expiry ?? '-';
    const defaultCurrency =
      data.instrument.currencies?.find((c) => c.isDefault)?.code ??
      data.instrument.currencies?.[0]?.code ??
      this.config.accountCurrency;

    const rawMarginFactor = data.instrument.marginFactor ?? 5;
    const marginFactorDecimal =
      data.instrument.marginFactorUnit === 'PERCENTAGE' || rawMarginFactor > 1
        ? String(rawMarginFactor / 100)
        : String(rawMarginFactor);

    return {
      epic: data.instrument.epic,
      marketId: data.instrument.marketId ?? data.instrument.epic,
      instrumentName: cleanName,
      instrumentType: normalizeInstrumentType(data.instrument.type),
      productType: inferProductType(expiry, cleanName),
      expiry,
      currencyCode: defaultCurrency,
      marketStatus,
      bid,
      offer,
      mid,
      spread,
      high: data.snapshot.high != null ? String(data.snapshot.high) : null,
      low: data.snapshot.low != null ? String(data.snapshot.low) : null,
      netChange: data.snapshot.netChange != null ? String(data.snapshot.netChange) : null,
      percentageChange:
        data.snapshot.percentageChange != null ? String(data.snapshot.percentageChange) : null,
      updateTimeUtc: quoteTimestampUtc,
      freshness,
      streamingPricesAvailable: true,
      scalingFactor: String(data.snapshot.scalingFactor ?? 1),
      lotSize: String(data.instrument.lotSize ?? 1),
      contractSize: data.instrument.contractSize ?? String(data.instrument.lotSize ?? 1),
      valueOfOnePip: data.instrument.valueOfOnePip ?? '1',
      marginFactor: marginFactorDecimal,
      dealingRules: {
        minDealSize: String(data.dealingRules.minDealSize?.value ?? 0.5),
        maxDealSize: '100',
        sizeStepIncrement: '0.1',
        minNormalStopOrLimitDistance: String(
          data.dealingRules.minNormalStopOrLimitDistance?.value ?? 5,
        ),
        minControlledRiskStopDistance: String(
          data.dealingRules.minControlledRiskStopDistance?.value ?? 10,
        ),
        maxStopOrLimitDistance: String(data.dealingRules.maxStopOrLimitDistance?.value ?? 2000),
        minStepDistance: String(data.dealingRules.minStepDistance?.value ?? 1),
        stopDistanceUnit: data.dealingRules.minNormalStopOrLimitDistance?.unit ?? 'POINTS',
        marketOrderPreference: data.dealingRules.marketOrderPreference ?? 'AVAILABLE_DEFAULT_OFF',
      },
      tradingHoursNote: 'See IG Demo market schedule (timestamps annotated in UTC).',
    };
  }

  public async getPositions(): Promise<PositionsSnapshot> {
    const [accountsResp, positionsResp] = await Promise.all([
      this.requestJson<{
        accounts?: Array<{
          accountId: string;
          accountName?: string;
          accountType?: string;
          currency?: string;
          preferred?: boolean;
          balance?: {
            balance?: number;
            deposit?: number;
            profitLoss?: number;
            available?: number;
          };
        }>;
      }>('/accounts', { version: '1' }),
      this.requestJson<{
        positions?: Array<{
          position: {
            dealId: string;
            dealReference?: string;
            direction: 'BUY' | 'SELL';
            size: number;
            level: number;
            stopLevel?: number | null;
            limitLevel?: number | null;
            currency?: string;
            contractSize?: number;
            controlledRisk?: boolean;
            createdDateUTC?: string;
          };
          market: {
            epic: string;
            instrumentName?: string;
            expiry?: string;
            bid?: number | null;
            offer?: number | null;
          };
        }>;
      }>('/positions', { version: '2' }),
    ]);

    const preferredAccount =
      accountsResp.accounts?.find((a) => a.preferred) ?? accountsResp.accounts?.[0];

    const account: AccountSummary = {
      accountId: preferredAccount?.accountId ?? this.session?.accountId ?? 'IG-DEMO',
      accountName: sanitizeUntrustedText(preferredAccount?.accountName ?? 'IG Demo Account'),
      accountType: preferredAccount?.accountType ?? 'CFD',
      environment: 'IG_DEMO_REST',
      currency: preferredAccount?.currency ?? this.config.accountCurrency,
      balance: String(preferredAccount?.balance?.balance ?? 0),
      deposit: String(preferredAccount?.balance?.deposit ?? 0),
      profitLoss: String(preferredAccount?.balance?.profitLoss ?? 0),
      available: String(preferredAccount?.balance?.available ?? 0),
    };

    const records: PositionRecord[] = (positionsResp.positions ?? []).map((entry) => {
      const name = sanitizeUntrustedText(entry.market.instrumentName ?? entry.market.epic);
      const expiry = entry.market.expiry ?? '-';
      const currentLevel =
        entry.position.direction === 'BUY'
          ? entry.market.bid ?? entry.position.level
          : entry.market.offer ?? entry.position.level;
      return {
        dealId: entry.position.dealId,
        dealReference: entry.position.dealReference ?? entry.position.dealId,
        epic: entry.market.epic,
        instrumentName: name,
        productType: inferProductType(expiry, name),
        direction: entry.position.direction,
        size: String(entry.position.size),
        openLevel: String(entry.position.level),
        currentLevel: String(currentLevel),
        stopLevel: entry.position.stopLevel != null ? String(entry.position.stopLevel) : null,
        limitLevel: entry.position.limitLevel != null ? String(entry.position.limitLevel) : null,
        currency: entry.position.currency ?? account.currency,
        contractSize: String(entry.position.contractSize ?? 1),
        valueOfOnePip: '1',
        marginFactor: '0.05',
        controlledRisk: Boolean(entry.position.controlledRisk),
        createdDateUtc: entry.position.createdDateUTC ?? this.clock.nowIso(),
      };
    });

    return buildPositionsSnapshot(account, records, this.clock.nowIso());
  }

  public async getSentiment(marketId: string): Promise<ClientSentimentResult> {
    const retrievedAtUtc = this.clock.nowIso();
    try {
      const data = await this.requestJson<{
        marketId?: string;
        longPositionPercentage?: number;
        shortPositionPercentage?: number;
      }>(`/clientsentiment/${encodeURIComponent(marketId)}`, { version: '1' });

      if (data.longPositionPercentage == null || data.shortPositionPercentage == null) {
        return {
          marketId,
          available: false,
          longPositionPercentage: null,
          shortPositionPercentage: null,
          relatedMarketIds: [],
          reason: 'IG Demo returned empty sentiment percentages for this marketId.',
          retrievedAtUtc,
        };
      }

      return {
        marketId: data.marketId ?? marketId,
        available: true,
        longPositionPercentage: data.longPositionPercentage,
        shortPositionPercentage: data.shortPositionPercentage,
        relatedMarketIds: [],
        retrievedAtUtc,
      };
    } catch (err) {
      return {
        marketId,
        available: false,
        longPositionPercentage: null,
        shortPositionPercentage: null,
        relatedMarketIds: [],
        reason: redactText(err instanceof Error ? err.message : 'Sentiment unavailable'),
        retrievedAtUtc,
      };
    }
  }

  public async submitDemoPosition(request: BrokerDealRequest): Promise<BrokerDealSubmission> {
    const submittedAtUtc = this.clock.nowIso();
    try {
      const data = await this.requestJson<{ dealReference?: string }>('/positions/otc', {
        method: 'POST',
        version: '2',
        body: {
          epic: request.epic,
          expiry: request.expiry,
          direction: request.direction,
          size: Number(request.size),
          orderType: request.orderType,
          currencyCode: request.currencyCode,
          forceOpen: request.forceOpen,
          guaranteedStop: request.guaranteedStop,
          stopDistance: Number(request.stopDistance),
          ...(request.limitDistance ? { limitDistance: Number(request.limitDistance) } : {}),
          dealReference: request.dealReference,
        },
      });
      return {
        dealReference: data.dealReference ?? request.dealReference,
        submittedAtUtc,
        transportStatus: 'SUBMITTED',
      };
    } catch (err) {
      if (err instanceof Error && err.name === 'AbortError') {
        return {
          dealReference: request.dealReference,
          submittedAtUtc,
          transportStatus: 'AMBIGUOUS_TIMEOUT',
        };
      }
      throw err;
    }
  }

  public async getDealConfirmation(dealReference: string): Promise<DealConfirmation> {
    const data = await this.requestJson<{
      dealReference?: string;
      dealId?: string | null;
      epic?: string | null;
      dealStatus?: 'ACCEPTED' | 'REJECTED';
      status?: DealConfirmation['status'];
      reason?: string;
      direction?: 'BUY' | 'SELL' | null;
      size?: number | null;
      level?: number | null;
      stopLevel?: number | null;
      limitLevel?: number | null;
    }>(`/confirms/${encodeURIComponent(dealReference)}`, { version: '1' });

    return {
      dealReference: data.dealReference ?? dealReference,
      dealId: data.dealId ?? null,
      epic: data.epic ?? null,
      dealStatus: data.dealStatus ?? 'UNKNOWN',
      status: data.status ?? 'UNKNOWN',
      reason: data.reason ?? 'UNKNOWN',
      direction: data.direction ?? null,
      size: data.size != null ? String(data.size) : null,
      level: data.level != null ? String(data.level) : null,
      stopLevel: data.stopLevel != null ? String(data.stopLevel) : null,
      limitLevel: data.limitLevel != null ? String(data.limitLevel) : null,
      confirmedAtUtc: this.clock.nowIso(),
    };
  }
}
