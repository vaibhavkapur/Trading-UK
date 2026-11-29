import { ALLOWED_DEMO_BASE_URL } from '../config/config.js';
import {
  AccountCash,
  AccountInfo,
  Instrument,
  Order,
  OrderHistoryPage,
  OrderType,
  RateLimitSnapshot,
  Trading212EndpointKey,
} from '../domain/types.js';
import {
  mapProviderHttpError,
  SecurityControlError,
  Trading212McpError,
} from '../errors/providerErrors.js';
import { assertEndpointAllowlisted, ENDPOINT_SPECS, QuotaManager } from '../quota/quotaManager.js';
import { SecretStore } from '../security/secretStore.js';
import {
  DemoOrderSubmissionRequest,
  OrderHistoryQuery,
  RawPosition,
  Trading212Transport,
  TransportResult,
} from './types.js';

export type FetchLike = typeof fetch;

export interface HttpTransportOptions {
  readonly baseUrl: string;
  readonly timeoutMs: number;
  readonly secretStore: SecretStore;
  readonly quotaManager: QuotaManager;
  readonly fetchImpl?: FetchLike;
  readonly clock?: () => Date;
}

/**
 * Optional external HTTP transport for the Trading 212 DEMO API ONLY.
 * Hard-blocks https://live.trading212.com and any non-allowlisted host or path.
 */
export class HttpTrading212Transport implements Trading212Transport {
  public readonly mode = 'external_demo' as const;
  public readonly baseUrl: string;

  private readonly timeoutMs: number;
  private readonly secretStore: SecretStore;
  private readonly quotaManager: QuotaManager;
  private readonly fetchImpl: FetchLike;
  private readonly clock: () => Date;

  public constructor(options: HttpTransportOptions) {
    this.baseUrl = assertDemoBaseUrl(options.baseUrl);
    this.timeoutMs = options.timeoutMs;
    this.secretStore = options.secretStore;
    this.quotaManager = options.quotaManager;
    this.fetchImpl = options.fetchImpl ?? fetch;
    this.clock = options.clock ?? (() => new Date());
  }

  public async getInstruments(): Promise<TransportResult<readonly Instrument[]>> {
    const res = await this.request<Record<string, unknown>[]>(
      'instruments',
      'GET',
      ENDPOINT_SPECS.instruments.path,
    );
    const mapped: Instrument[] = res.data.map((raw) => ({
      ticker: String(raw.ticker ?? ''),
      type: String(raw.type ?? 'STOCK'),
      workingScheduleId: Number(raw.workingScheduleId ?? 0),
      isin: String(raw.isin ?? ''),
      currencyCode: String(raw.currencyCode ?? 'GBP'),
      name: String(raw.name ?? ''),
      shortName: String(raw.shortName ?? raw.ticker ?? ''),
      maxOpenQuantity: toDecimalString(raw.maxOpenQuantity, 8),
      minTradeQuantity: toDecimalString(raw.minTradeQuantity, 8),
      addedOn: String(raw.addedOn ?? ''),
      extendedHours: Boolean(raw.extendedHours),
    }));
    return { ...res, data: mapped };
  }

  public async getAccountInfo(): Promise<TransportResult<AccountInfo>> {
    const res = await this.request<Record<string, unknown>>(
      'account_info',
      'GET',
      ENDPOINT_SPECS.account_info.path,
    );
    // External demo endpoint uses demo.trading212.com; mark explicitly as DEMO_INVEST only if verified
    const rawType = typeof res.data.accountType === 'string' ? res.data.accountType : 'DEMO_INVEST';
    return {
      ...res,
      data: {
        id: Number(res.data.id ?? 0),
        currencyCode: String(res.data.currencyCode ?? 'GBP'),
        accountType:
          rawType === 'DEMO_INVEST' ||
          rawType === 'LIVE_INVEST' ||
          rawType === 'ISA' ||
          rawType === 'DEMO_CFD' ||
          rawType === 'LIVE_CFD'
            ? rawType
            : 'UNKNOWN',
      },
    };
  }

  public async getAccountCash(): Promise<TransportResult<AccountCash>> {
    const res = await this.request<Record<string, unknown>>(
      'account_cash',
      'GET',
      ENDPOINT_SPECS.account_cash.path,
    );
    return {
      ...res,
      data: {
        free: toDecimalString(res.data.free, 2),
        total: toDecimalString(res.data.total, 2),
        ppl: toDecimalString(res.data.ppl, 2),
        result: toDecimalString(res.data.result, 2),
        invested: toDecimalString(res.data.invested, 2),
        pieCash: toDecimalString(res.data.pieCash, 2),
        blocked: toDecimalString(res.data.blocked, 2),
      },
    };
  }

  public async getPositions(): Promise<TransportResult<readonly RawPosition[]>> {
    const res = await this.request<Record<string, unknown>[]>(
      'positions',
      'GET',
      ENDPOINT_SPECS.positions.path,
    );
    const mapped: RawPosition[] = res.data.map((raw) => ({
      ticker: String(raw.ticker ?? ''),
      quantity: toDecimalString(raw.quantity, 8),
      averagePrice: toDecimalString(raw.averagePrice, 4),
      currentPrice: toDecimalString(raw.currentPrice, 4),
      currencyCode: String(raw.currencyCode ?? 'GBP'),
      ppl: toDecimalString(raw.ppl, 2),
      fxPpl: toDecimalString(raw.fxPpl, 2),
      initialFillDate: String(raw.initialFillDate ?? ''),
      frontend: String(raw.frontend ?? 'API'),
      maxBuy: toDecimalString(raw.maxBuy, 8),
      maxSell: toDecimalString(raw.maxSell, 8),
      pieQuantity: toDecimalString(raw.pieQuantity, 8),
    }));
    return { ...res, data: mapped };
  }

  public async getActiveOrders(): Promise<TransportResult<readonly Order[]>> {
    const res = await this.request<Record<string, unknown>[]>(
      'active_orders',
      'GET',
      ENDPOINT_SPECS.active_orders.path,
    );
    return {
      ...res,
      data: res.data.map(mapOrderFromApi),
    };
  }

  public async getOrderHistory(
    query: OrderHistoryQuery,
  ): Promise<TransportResult<OrderHistoryPage>> {
    const params = new URLSearchParams();
    const limit = Math.min(Math.max(query.limit ?? 20, 1), 50);
    params.set('limit', String(limit));
    if (query.cursor) params.set('cursor', query.cursor);
    if (query.ticker) params.set('ticker', query.ticker);

    const res = await this.request<Record<string, unknown>>(
      'order_history',
      'GET',
      ENDPOINT_SPECS.order_history.path,
      params,
    );

    const rawItems = Array.isArray(res.data.items)
      ? (res.data.items as Record<string, unknown>[])
      : [];
    const nextPagePath =
      typeof res.data.nextPagePath === 'string' && res.data.nextPagePath.length > 0
        ? res.data.nextPagePath
        : null;
    let nextCursor: string | null = null;
    if (nextPagePath) {
      const nextUrl = new URL(nextPagePath, this.baseUrl);
      nextCursor = nextUrl.searchParams.get('cursor');
    }

    return {
      ...res,
      data: {
        items: rawItems.map(mapOrderFromApi),
        nextCursor,
        nextPagePath,
        hasMore: Boolean(nextPagePath),
        limit,
      },
    };
  }

  public async submitDemoOrder(request: DemoOrderSubmissionRequest): Promise<TransportResult<Order>> {
    const endpointKey = orderTypeToEndpointKey(request.orderType);
    const signedQuantity =
      request.side === 'SELL' ? `-${request.quantity}` : request.quantity;

    const payload: Record<string, unknown> = {
      ticker: request.ticker,
      quantity: Number(signedQuantity),
      timeValidity: request.timeValidity,
    };
    if (request.limitPrice !== null) {
      payload.limitPrice = Number(request.limitPrice);
    }
    if (request.stopPrice !== null) {
      payload.stopPrice = Number(request.stopPrice);
    }

    const res = await this.request<Record<string, unknown>>(
      endpointKey,
      'POST',
      request.endpointPath,
      undefined,
      payload,
    );

    return {
      ...res,
      data: {
        ...mapOrderFromApi(res.data),
        clientCorrelationId: request.proposalId,
      },
    };
  }

  private async request<T>(
    endpointKey: Trading212EndpointKey,
    method: 'GET' | 'POST',
    endpointPath: string,
    query?: URLSearchParams,
    body?: Record<string, unknown>,
  ): Promise<TransportResult<T>> {
    assertEndpointAllowlisted(endpointKey, method, endpointPath);
    assertDemoBaseUrl(this.baseUrl);
    this.quotaManager.checkAndConsume(endpointKey);

    const url = new URL(endpointPath, this.baseUrl);
    if (`${url.protocol}//${url.host}`.toLowerCase() !== ALLOWED_DEMO_BASE_URL) {
      throw new SecurityControlError(
        'LIVE_OR_DISALLOWED_HOST',
        'Blocked outbound request to non-demo host.',
      );
    }
    if (query) {
      url.search = query.toString();
    }

    const apiKey = this.secretStore.require('T212_DEMO_API_KEY');
    const redactor = this.secretStore.getRedactor();

    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), this.timeoutMs);

    try {
      const response = await this.fetchImpl(url.toString(), {
        method,
        headers: {
          Authorization: apiKey,
          Accept: 'application/json',
          ...(body ? { 'Content-Type': 'application/json' } : {}),
        },
        body: body ? JSON.stringify(body) : undefined,
        signal: controller.signal,
      });

      const headerRecord: Record<string, string | undefined> = {};
      response.headers.forEach((value, key) => {
        headerRecord[key.toLowerCase()] = value;
      });

      const rateLimit: RateLimitSnapshot = this.quotaManager.syncFromHeaders(
        endpointKey,
        headerRecord,
      );

      const text = await response.text();
      if (!response.ok) {
        throw mapProviderHttpError(
          {
            status: response.status,
            endpointKey,
            bodyText: text,
            headers: headerRecord,
            nowMs: this.clock().getTime(),
          },
          redactor,
        );
      }

      const parsed = (text.length > 0 ? JSON.parse(text) : {}) as T;
      return {
        data: parsed,
        snapshotTimestampUtc: this.clock().toISOString(),
        rateLimit,
      };
    } catch (error) {
      if (error instanceof Trading212McpError) {
        throw error;
      }
      if (error instanceof Error && error.name === 'AbortError') {
        throw mapProviderHttpError(
          {
            status: 504,
            endpointKey,
            bodyText: `Request timed out after ${this.timeoutMs}ms`,
            nowMs: this.clock().getTime(),
          },
          redactor,
        );
      }
      throw new Trading212McpError({
        code: 'PROVIDER_NETWORK_ERROR',
        category: 'PROVIDER',
        message: redactor.redactString(
          `Network error communicating with Trading 212 demo API on "${endpointKey}": ${error instanceof Error ? error.message : String(error)}`,
        ),
        retryable: true,
        details: { endpointKey },
      });
    } finally {
      clearTimeout(timer);
    }
  }
}

export function assertDemoBaseUrl(rawUrl: string): string {
  const parsed = new URL(rawUrl);
  const normalized = `${parsed.protocol}//${parsed.host}`.toLowerCase();
  if (normalized !== ALLOWED_DEMO_BASE_URL) {
    throw new SecurityControlError(
      'LIVE_ENDPOINT_PROHIBITED',
      `Blocked base URL "${normalized}". Only "${ALLOWED_DEMO_BASE_URL}" is permitted; live Trading 212 endpoints are permanently disabled.`,
    );
  }
  return ALLOWED_DEMO_BASE_URL;
}

function orderTypeToEndpointKey(orderType: OrderType): Trading212EndpointKey {
  switch (orderType) {
    case 'MARKET':
      return 'place_market_order';
    case 'LIMIT':
      return 'place_limit_order';
    case 'STOP':
      return 'place_stop_order';
    case 'STOP_LIMIT':
      return 'place_stop_limit_order';
  }
}

function toDecimalString(value: unknown, scale: number): string {
  if (typeof value === 'string' && value.trim().length > 0) {
    return value.trim();
  }
  if (typeof value === 'number' && Number.isFinite(value)) {
    return value.toFixed(scale);
  }
  return (0).toFixed(scale);
}

function mapOrderFromApi(raw: Record<string, unknown>): Order {
  const rawQty = Number(raw.quantity ?? 0);
  const side = rawQty < 0 || raw.side === 'SELL' ? 'SELL' : 'BUY';
  return {
    id: Number(raw.id ?? 0),
    ticker: String(raw.ticker ?? ''),
    type: (String(raw.type ?? 'MARKET').toUpperCase() as OrderType),
    side,
    status: String(raw.status ?? 'NEW').toUpperCase() as Order['status'],
    quantity: Math.abs(rawQty).toFixed(8),
    filledQuantity: toDecimalString(raw.filledQuantity ?? 0, 8),
    fillPrice: raw.fillPrice !== null && raw.fillPrice !== undefined ? toDecimalString(raw.fillPrice, 4) : null,
    limitPrice: raw.limitPrice !== null && raw.limitPrice !== undefined ? toDecimalString(raw.limitPrice, 4) : null,
    stopPrice: raw.stopPrice !== null && raw.stopPrice !== undefined ? toDecimalString(raw.stopPrice, 4) : null,
    currencyCode: String(raw.currencyCode ?? 'GBP'),
    timeValidity: String(raw.timeValidity ?? 'DAY').toUpperCase() === 'GTC' ? 'GTC' : 'DAY',
    creationTime: String(raw.creationTime ?? raw.dateCreated ?? new Date().toISOString()),
    dateModified: raw.dateModified ? String(raw.dateModified) : undefined,
    strategy: String(raw.strategy ?? 'QUANTITY').toUpperCase() === 'VALUE' ? 'VALUE' : 'QUANTITY',
  };
}
