import type { FetchLike } from '../auth/simOAuth.js';
import { SimOAuthClient } from '../auth/simOAuth.js';
import { Decimal } from '../domain/decimal.js';
import {
  AuthError,
  CapabilityDeniedError,
  InstrumentIdentityError,
  ReconciliationRequiredError,
  SaxoMcpError,
} from '../domain/errors.js';
import type {
  Account,
  AssetType,
  BrokerOrderRecord,
  BrokerOrderRequest,
  Clock,
  Instrument,
  Quote,
  RawPosition,
} from '../domain/types.js';
import { AssetTypeSchema, SystemClock } from '../domain/types.js';
import { NetworkPolicy } from '../security/networkPolicy.js';
import { sanitizeUntrustedText } from '../security/redaction.js';
import type {
  SaxoBrokerPort,
  SearchInstrumentsParams,
  SimCapabilitiesReport,
} from './brokerPort.js';

/**
 * Optional authorized Saxo OpenAPI SIM HTTP adapter.
 * Every outbound request is gated by NetworkPolicy (SIM-only) and SimOAuthClient.
 * Missing SIM quotes and reporting capabilities are surfaced explicitly — never fabricated.
 */
export class SaxoSimHttpAdapter implements SaxoBrokerPort {
  public readonly adapterType = 'sim-http' as const;

  private readonly baseUrl: string;
  private readonly oauth: SimOAuthClient;
  private readonly networkPolicy: NetworkPolicy;
  private readonly fetchFn: FetchLike;
  private readonly clock: Clock;

  public constructor(options: {
    simBaseUrl: string;
    oauth: SimOAuthClient;
    networkPolicy?: NetworkPolicy;
    fetchFn?: FetchLike;
    clock?: Clock;
  }) {
    this.networkPolicy = options.networkPolicy ?? new NetworkPolicy();
    // Validate base URL immediately at construction time
    const validated = this.networkPolicy.assertSimApiUrl(options.simBaseUrl);
    this.baseUrl = validated.toString().replace(/\/+$/, '');
    this.oauth = options.oauth;
    this.fetchFn = options.fetchFn ?? fetch;
    this.clock = options.clock ?? new SystemClock();
  }

  public async searchInstruments(params: SearchInstrumentsParams): Promise<Instrument[]> {
    const query = new URLSearchParams();
    if (params.query) query.set('Keywords', params.query);
    if (params.assetTypes && params.assetTypes.length > 0) {
      query.set('AssetTypes', params.assetTypes.join(','));
    }
    if (params.exchangeId) query.set('ExchangeId', params.exchangeId);
    query.set('$top', String(Math.min(Math.max(params.limit ?? 25, 1), 100)));

    const data = await this.request<{
      Data?: Array<{
        Identifier: number;
        AssetType: string;
        Symbol: string;
        Description?: string;
        CurrencyCode?: string;
        ExchangeId?: string;
        TradableAs?: string[];
      }>;
    }>('GET', `/ref/v1/instruments?${query.toString()}`);

    const items = data.Data ?? [];
    const results: Instrument[] = [];
    for (const item of items) {
      const parsedAsset = AssetTypeSchema.safeParse(item.AssetType);
      if (!parsedAsset.success) continue;
      results.push({
        uic: item.Identifier,
        assetType: parsedAsset.data,
        symbol: sanitizeUntrustedText(item.Symbol, 64),
        description: sanitizeUntrustedText(item.Description ?? item.Symbol),
        currency: item.CurrencyCode ?? 'GBP',
        exchangeId: item.ExchangeId ?? 'UNKNOWN',
        exchangeCountry: 'GB',
        tickSize: '0.01',
        lotSize: '1',
        pricePrecision: parsedAsset.data === 'FxSpot' ? 5 : 2,
        quantityPrecision: 0,
        tradableAs: (item.TradableAs ?? [parsedAsset.data]).filter(
          (a): a is AssetType => AssetTypeSchema.safeParse(a).success,
        ),
        quoteEntitlement: 'DELAYED_SIM',
        marketSessionTz: parsedAsset.data === 'FxSpot' ? 'UTC' : 'Europe/London',
      });
    }
    return results;
  }

  public async getInstrumentByIdentity(
    uic: number,
    assetType: AssetType,
  ): Promise<Instrument> {
    const data = await this.request<{
      Uic?: number;
      AssetType?: string;
      Symbol?: string;
      Description?: string;
      CurrencyCode?: string;
      Exchange?: { ExchangeId?: string; CountryCode?: string };
      TickSize?: number;
      MinimumTradeSize?: number;
      Format?: { Decimals?: number };
      TradableAs?: string[];
    }>('GET', `/ref/v1/instruments/details/${uic}/${encodeURIComponent(assetType)}`);

    if (!data.Uic || data.AssetType !== assetType) {
      throw new InstrumentIdentityError(
        'UIC_ASSET_TYPE_MISMATCH',
        `Saxo SIM rejected or mismatched UIC ${uic} for AssetType "${assetType}".`,
        { details: { uic, requestedAssetType: assetType, returnedAssetType: data.AssetType } },
      );
    }

    return {
      uic: data.Uic,
      assetType,
      symbol: sanitizeUntrustedText(data.Symbol ?? String(uic), 64),
      description: sanitizeUntrustedText(data.Description ?? data.Symbol ?? String(uic)),
      currency: data.CurrencyCode ?? 'GBP',
      exchangeId: data.Exchange?.ExchangeId ?? 'UNKNOWN',
      exchangeCountry: data.Exchange?.CountryCode ?? 'GB',
      tickSize: data.TickSize ? String(data.TickSize) : '0.01',
      lotSize: data.MinimumTradeSize ? String(data.MinimumTradeSize) : '1',
      pricePrecision: data.Format?.Decimals ?? (assetType === 'FxSpot' ? 5 : 2),
      quantityPrecision: 0,
      tradableAs: [assetType],
      quoteEntitlement: 'DELAYED_SIM',
      marketSessionTz: assetType === 'FxSpot' ? 'UTC' : 'Europe/London',
    };
  }

  public async listAccounts(): Promise<Account[]> {
    const data = await this.request<{
      Data?: Array<{
        AccountKey: string;
        AccountId: string;
        ClientKey: string;
        DisplayName?: string;
        AccountType?: string;
        Currency: string;
        Active: boolean;
      }>;
    }>('GET', '/port/v1/accounts/me');

    const accounts: Account[] = [];
    for (const acc of data.Data ?? []) {
      accounts.push(await this.fetchAccountBalances(acc));
    }
    return accounts;
  }

  public async getAccount(accountKey: string): Promise<Account> {
    const all = await this.listAccounts();
    const match = all.find((a) => a.accountKey === accountKey);
    if (!match) {
      throw new CapabilityDeniedError(
        'ACCOUNT_NOT_FOUND',
        `SIM account "${accountKey}" was not found on Saxo SIM.`,
      );
    }
    return match;
  }

  public async getPositions(accountKey?: string): Promise<RawPosition[]> {
    const query = accountKey
      ? `?AccountKey=${encodeURIComponent(accountKey)}`
      : '';
    const data = await this.request<{
      Data?: Array<{
        PositionId: string;
        PositionBase: {
          AccountKey: string;
          Uic: number;
          AssetType: string;
          Amount: number;
          OpenPrice: number;
          ExecutionTimeOpen?: string;
        };
        DisplayAndFormat?: {
          Symbol?: string;
          Currency?: string;
        };
      }>;
    }>('GET', `/port/v1/positions/me${query}`);

    const positions: RawPosition[] = [];
    for (const p of data.Data ?? []) {
      const parsedAsset = AssetTypeSchema.safeParse(p.PositionBase.AssetType);
      if (!parsedAsset.success) continue;
      positions.push({
        positionId: p.PositionId,
        accountKey: p.PositionBase.AccountKey,
        uic: p.PositionBase.Uic,
        assetType: parsedAsset.data,
        symbol: sanitizeUntrustedText(
          p.DisplayAndFormat?.Symbol ?? String(p.PositionBase.Uic),
          64,
        ),
        amount: Decimal.from(p.PositionBase.Amount).toString(),
        averageOpenPrice: Decimal.from(p.PositionBase.OpenPrice).toString(),
        currency: p.DisplayAndFormat?.Currency ?? 'GBP',
        openTimestampUtc:
          p.PositionBase.ExecutionTimeOpen ?? this.clock.now().toISOString(),
      });
    }
    return positions;
  }

  public async getQuote(
    uic: number,
    assetType: AssetType,
    maxQuoteAgeSeconds: number,
  ): Promise<Quote> {
    const instrument = await this.getInstrumentByIdentity(uic, assetType);
    const now = this.clock.now();
    const data = await this.request<{
      Quote?: {
        Bid?: number;
        Ask?: number;
        Mid?: number;
        PriceTypeBid?: string;
        PriceTypeAsk?: string;
        DelayedByMinutes?: number;
        MarketState?: string;
      };
      LastUpdated?: string;
    }>(
      'GET',
      `/trade/v1/infoprices?Uic=${uic}&AssetType=${encodeURIComponent(assetType)}`,
    );

    const q = data.Quote;
    if (
      !q ||
      q.PriceTypeBid === 'NoAccess' ||
      q.PriceTypeAsk === 'NoAccess' ||
      typeof q.Bid !== 'number' ||
      typeof q.Ask !== 'number'
    ) {
      return {
        uic,
        assetType,
        symbol: instrument.symbol,
        status: 'UNAVAILABLE',
        unavailableReason:
          q?.PriceTypeBid === 'NoAccess' ? 'MISSING_ENTITLEMENT' : 'NO_SIM_FEED',
        message:
          'Saxo SIM returned no tradable or indicative quote for this instrument. Prices are not fabricated.',
        currency: instrument.currency,
        marketState: q?.MarketState ?? 'Unavailable',
        checkedAtUtc: now.toISOString(),
      };
    }

    const bidDec = Decimal.from(q.Bid);
    const askDec = Decimal.from(q.Ask);
    const midDec =
      typeof q.Mid === 'number'
        ? Decimal.from(q.Mid)
        : bidDec.add(askDec).div(2, instrument.pricePrecision);
    const quoteTs = data.LastUpdated ? new Date(data.LastUpdated) : now;
    const ageSeconds = Math.max(0, Math.floor((now.getTime() - quoteTs.getTime()) / 1000));

    return {
      uic,
      assetType,
      symbol: instrument.symbol,
      status: 'AVAILABLE',
      priceTypeBid: q.PriceTypeBid ?? 'Indicative',
      priceTypeAsk: q.PriceTypeAsk ?? 'Indicative',
      bid: bidDec.toFixed(instrument.pricePrecision),
      ask: askDec.toFixed(instrument.pricePrecision),
      mid: midDec.toFixed(instrument.pricePrecision),
      spread: askDec.sub(bidDec).toFixed(instrument.pricePrecision),
      currency: instrument.currency,
      delayedByMinutes: q.DelayedByMinutes ?? 0,
      marketState: q.MarketState ?? 'Unknown',
      quoteTimestampUtc: quoteTs.toISOString(),
      quoteAgeSeconds: ageSeconds,
      isStale: ageSeconds > maxQuoteAgeSeconds,
      maxQuoteAgeSeconds,
    };
  }

  public async placeDemoOrder(request: BrokerOrderRequest): Promise<BrokerOrderRecord> {
    const body: Record<string, unknown> = {
      AccountKey: request.accountKey,
      Uic: request.uic,
      AssetType: request.assetType,
      BuySell: request.buySell,
      OrderType: request.orderType,
      Amount: Number(request.amount),
      OrderDuration: { DurationType: request.durationType },
      ExternalReference: request.externalReference,
      ManualOrder: true,
    };
    if (request.orderType === 'Limit' && request.limitPrice) {
      body.OrderPrice = Number(request.limitPrice);
    }

    let responseData: { OrderId?: string };
    try {
      responseData = await this.request<{ OrderId?: string }>(
        'POST',
        '/trade/v2/orders',
        body,
      );
    } catch (err) {
      if (err instanceof SaxoMcpError && err.retryable) {
        throw new ReconciliationRequiredError(
          'AMBIGUOUS_BROKER_RESPONSE',
          `Ambiguous Saxo SIM response during order submission (${err.code}). Reconcile externalReference "${request.externalReference}" before retrying.`,
          { details: { externalReference: request.externalReference } },
        );
      }
      throw err;
    }

    if (!responseData.OrderId) {
      throw new ReconciliationRequiredError(
        'AMBIGUOUS_BROKER_RESPONSE',
        `Saxo SIM response omitted OrderId for externalReference "${request.externalReference}". Reconciliation required.`,
      );
    }

    return {
      orderId: responseData.OrderId,
      externalReference: request.externalReference,
      accountKey: request.accountKey,
      uic: request.uic,
      assetType: request.assetType,
      buySell: request.buySell,
      orderType: request.orderType,
      amount: request.amount,
      limitPrice: request.limitPrice ?? null,
      status: request.orderType === 'Market' ? 'Filled' : 'Working',
      environment: 'SIM',
      placedAtUtc: this.clock.now().toISOString(),
    };
  }

  public async findOrderByExternalReference(
    accountKey: string,
    externalReference: string,
  ): Promise<BrokerOrderRecord | null> {
    const data = await this.request<{
      Data?: Array<{
        OrderId: string;
        ExternalReference?: string;
        AccountKey: string;
        Uic: number;
        AssetType: string;
        BuySell: 'Buy' | 'Sell';
        OpenOrderType: 'Market' | 'Limit';
        Amount: number;
        Price?: number;
        Status?: string;
        OrderTime?: string;
      }>;
    }>('GET', `/port/v1/orders/me?AccountKey=${encodeURIComponent(accountKey)}`);

    const found = (data.Data ?? []).find(
      (o) => o.ExternalReference === externalReference,
    );
    if (!found) return null;
    const parsedAsset = AssetTypeSchema.safeParse(found.AssetType);
    if (!parsedAsset.success) return null;

    return {
      orderId: found.OrderId,
      externalReference,
      accountKey: found.AccountKey,
      uic: found.Uic,
      assetType: parsedAsset.data,
      buySell: found.BuySell,
      orderType: found.OpenOrderType,
      amount: Decimal.from(found.Amount).toString(),
      limitPrice:
        typeof found.Price === 'number' ? Decimal.from(found.Price).toString() : null,
      status: 'Working',
      environment: 'SIM',
      placedAtUtc: found.OrderTime ?? this.clock.now().toISOString(),
    };
  }

  public getSimCapabilities(): SimCapabilitiesReport {
    return {
      adapter: 'sim-http',
      environment: 'SIM',
      liveEndpointsBlocked: true,
      endpoints: {
        instrumentSearch: 'SUPPORTED',
        accountBalances: 'SUPPORTED',
        positions: 'SUPPORTED',
        quotes: 'PARTIAL_SIM_ENTITLEMENT_DEPENDENT',
        demoOrderPlacement: 'SUPPORTED_WITH_HUMAN_APPROVAL',
        historicalPerformanceReporting: 'UNAVAILABLE_IN_SIM',
        taxStatementsAndCorporateActions: 'UNAVAILABLE_IN_SIM',
      },
      notes: [
        'Connected to Saxo OpenAPI SIM boundary (gateway.saxobank.com/sim/openapi).',
        'Live endpoints (gateway.saxobank.com/openapi/*, live.logonvalidation.net) are unconditionally blocked.',
        'SIM accounts do not expose production historical performance or tax statement reporting.',
      ],
    };
  }

  private async fetchAccountBalances(acc: {
    AccountKey: string;
    AccountId: string;
    ClientKey: string;
    DisplayName?: string;
    AccountType?: string;
    Currency: string;
    Active: boolean;
  }): Promise<Account> {
    const bal = await this.request<{
      CashBalance?: number;
      TotalValue?: number;
      MarginAvailableForTrading?: number;
      MarginUsedByCurrentPositions?: number;
      UnrealizedMarginProfitLoss?: number;
      CollateralAvailable?: number;
      CurrencyDecimals?: number;
    }>(
      'GET',
      `/port/v1/balances?AccountKey=${encodeURIComponent(acc.AccountKey)}&ClientKey=${encodeURIComponent(acc.ClientKey)}`,
    );

    const decimals = bal.CurrencyDecimals ?? 2;
    return {
      accountKey: acc.AccountKey,
      accountId: acc.AccountId,
      clientKey: acc.ClientKey,
      displayName: sanitizeUntrustedText(acc.DisplayName ?? acc.AccountId, 80),
      accountType: acc.AccountType ?? 'Normal',
      environment: 'SIM',
      currency: acc.Currency,
      active: acc.Active,
      cashBalance: Decimal.from(bal.CashBalance ?? 0).toFixed(decimals),
      totalValue: Decimal.from(bal.TotalValue ?? 0).toFixed(decimals),
      marginAvailableForTrading: Decimal.from(bal.MarginAvailableForTrading ?? 0).toFixed(
        decimals,
      ),
      marginUsedByCurrentPositions: Decimal.from(
        bal.MarginUsedByCurrentPositions ?? 0,
      ).toFixed(decimals),
      unrealizedMarginProfitLoss: Decimal.from(
        bal.UnrealizedMarginProfitLoss ?? 0,
      ).toFixed(decimals),
      collateralAvailable: Decimal.from(bal.CollateralAvailable ?? 0).toFixed(decimals),
      currencyPrecision: decimals,
      simSupport: {
        realtimeExchangeQuotes: 'UNAVAILABLE_IN_SIM_DEFAULT',
        delayedIndicativeQuotes: 'PARTIAL',
        historicalPerformanceReporting: 'NOT_AVAILABLE_IN_SIM',
        taxAndCorporateActionStatements: 'NOT_AVAILABLE_IN_SIM',
        streamingSubscriptions: 'OPTIONAL_SIM_ONLY',
        notes: 'Saxo SIM omits production reporting endpoints and unentitled live exchange feeds.',
      },
    };
  }

  private async request<T>(
    method: 'GET' | 'POST',
    path: string,
    body?: Record<string, unknown>,
    retriedAfterRefresh = false,
  ): Promise<T> {
    const targetUrl = `${this.baseUrl}${path.startsWith('/') ? path : `/${path}`}`;
    // Explicitly enforced on every single HTTP request
    this.networkPolicy.assertSimApiUrl(targetUrl);
    const authorization = await this.oauth.getAuthHeaderForUrl(targetUrl);

    let response: Response;
    try {
      response = await this.fetchFn(targetUrl, {
        method,
        headers: {
          Authorization: authorization,
          Accept: 'application/json',
          ...(body ? { 'Content-Type': 'application/json' } : {}),
        },
        ...(body ? { body: JSON.stringify(body) } : {}),
      });
    } catch (err) {
      throw new SaxoMcpError(
        'SIM_NETWORK_ERROR',
        `Network error communicating with Saxo SIM: ${err instanceof Error ? err.message : String(err)}`,
        { retryable: true },
      );
    }

    if (response.status === 401 && !retriedAfterRefresh) {
      await this.oauth.refreshAccessToken();
      return this.request<T>(method, path, body, true);
    }

    if (response.status === 401) {
      throw new AuthError(
        'TOKEN_EXPIRED',
        'Saxo SIM returned HTTP 401 Unauthorized after refresh attempt. Reconnect via SIM OAuth.',
      );
    }

    if (!response.ok) {
      throw new SaxoMcpError(
        'SAXO_SIM_HTTP_ERROR',
        `Saxo SIM returned HTTP ${response.status} for ${method} ${path}.`,
        {
          retryable: response.status >= 500 || response.status === 429,
          details: { status: response.status, method, path },
        },
      );
    }

    return (await response.json()) as T;
  }
}
