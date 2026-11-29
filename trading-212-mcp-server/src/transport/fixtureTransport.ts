import fs from 'node:fs';
import path from 'node:path';
import { ALLOWED_DEMO_BASE_URL } from '../config/config.js';
import {
  AccountCash,
  AccountInfo,
  AccountType,
  Instrument,
  Order,
  OrderHistoryPage,
  Trading212EndpointKey,
} from '../domain/types.js';
import {
  mapProviderHttpError,
  UnsupportedOperationError,
} from '../errors/providerErrors.js';
import { assertEndpointAllowlisted, ENDPOINT_SPECS, QuotaManager } from '../quota/quotaManager.js';
import { Redactor } from '../security/redactor.js';
import {
  DemoOrderSubmissionRequest,
  OrderHistoryQuery,
  RawPosition,
  Trading212Transport,
  TransportResult,
} from './types.js';

interface AccountFixture {
  metadata: { generatedAtUtc: string };
  accountInfo: AccountInfo;
  cash: AccountCash;
}

interface InstrumentsFixture {
  generatedAtUtc: string;
  instruments: Instrument[];
}

interface PositionsFixture {
  generatedAtUtc: string;
  positions: RawPosition[];
}

interface OrdersFixture {
  generatedAtUtc: string;
  activeOrders: Order[];
  historicalOrders: Order[];
}

export interface FixtureFaultInjection {
  overrideAccountType?: AccountType;
  forceRateLimitEndpoint?: Trading212EndpointKey;
  forceRateLimitRetryAfterSeconds?: number;
  forceSnapshotTimestampUtc?: string;
  /**
   * Simulates a network timeout AFTER the broker actually accepted the order,
   * exercising ambiguous-retry reconciliation.
   */
  simulateAmbiguousTimeoutOnNextSubmit?: boolean;
  /**
   * Simulates a raw upstream error message containing a secret string to verify redaction.
   */
  injectRawErrorWithSecretOnEndpoint?: {
    endpointKey: Trading212EndpointKey;
    status: number;
    bodyText: string;
  };
}

export interface FixtureTransportOptions {
  readonly fixturesDir: string;
  readonly quotaManager: QuotaManager;
  readonly redactor: Redactor;
  readonly clock?: () => Date;
  readonly faultInjection?: FixtureFaultInjection;
}

/**
 * Deterministic offline fixture transport backed by synthetic JSON fixtures.
 * Requires zero secrets, zero network access, and zero external brokerage accounts.
 */
export class FixtureTransport implements Trading212Transport {
  public readonly mode = 'offline_fixture' as const;
  public readonly baseUrl = ALLOWED_DEMO_BASE_URL;

  private readonly quotaManager: QuotaManager;
  private readonly redactor: Redactor;
  private readonly clock: () => Date;
  private readonly accountFixture: AccountFixture;
  private readonly instrumentsFixture: InstrumentsFixture;
  private readonly positionsFixture: PositionsFixture;
  private readonly activeOrders: Order[];
  private readonly historicalOrders: Order[];
  private nextOrderId = 7002000;
  public faultInjection: FixtureFaultInjection;

  public constructor(options: FixtureTransportOptions) {
    this.quotaManager = options.quotaManager;
    this.redactor = options.redactor;
    this.clock = options.clock ?? (() => new Date());
    this.faultInjection = { ...(options.faultInjection ?? {}) };

    this.accountFixture = this.readFixture<AccountFixture>(options.fixturesDir, 'account.json');
    this.instrumentsFixture = this.readFixture<InstrumentsFixture>(
      options.fixturesDir,
      'instruments.json',
    );
    this.positionsFixture = this.readFixture<PositionsFixture>(
      options.fixturesDir,
      'positions.json',
    );
    const ordersFixture = this.readFixture<OrdersFixture>(options.fixturesDir, 'orders.json');
    this.activeOrders = [...ordersFixture.activeOrders];
    this.historicalOrders = [...ordersFixture.historicalOrders];
  }

  public async getInstruments(): Promise<TransportResult<readonly Instrument[]>> {
    const rateLimit = this.consumeEndpoint('instruments', 'GET', ENDPOINT_SPECS.instruments.path);
    return {
      data: [...this.instrumentsFixture.instruments],
      snapshotTimestampUtc: this.resolveSnapshotTimestamp(),
      rateLimit,
    };
  }

  public async getAccountInfo(): Promise<TransportResult<AccountInfo>> {
    const rateLimit = this.consumeEndpoint('account_info', 'GET', ENDPOINT_SPECS.account_info.path);
    const info: AccountInfo = {
      ...this.accountFixture.accountInfo,
      accountType: this.faultInjection.overrideAccountType ?? this.accountFixture.accountInfo.accountType,
    };
    return {
      data: info,
      snapshotTimestampUtc: this.resolveSnapshotTimestamp(),
      rateLimit,
    };
  }

  public async getAccountCash(): Promise<TransportResult<AccountCash>> {
    const rateLimit = this.consumeEndpoint('account_cash', 'GET', ENDPOINT_SPECS.account_cash.path);
    return {
      data: { ...this.accountFixture.cash },
      snapshotTimestampUtc: this.resolveSnapshotTimestamp(),
      rateLimit,
    };
  }

  public async getPositions(): Promise<TransportResult<readonly RawPosition[]>> {
    const rateLimit = this.consumeEndpoint('positions', 'GET', ENDPOINT_SPECS.positions.path);
    return {
      data: [...this.positionsFixture.positions],
      snapshotTimestampUtc: this.resolveSnapshotTimestamp(),
      rateLimit,
    };
  }

  public async getActiveOrders(): Promise<TransportResult<readonly Order[]>> {
    const rateLimit = this.consumeEndpoint(
      'active_orders',
      'GET',
      ENDPOINT_SPECS.active_orders.path,
    );
    return {
      data: [...this.activeOrders],
      snapshotTimestampUtc: this.resolveSnapshotTimestamp(),
      rateLimit,
    };
  }

  public async getOrderHistory(
    query: OrderHistoryQuery,
  ): Promise<TransportResult<OrderHistoryPage>> {
    const rateLimit = this.consumeEndpoint(
      'order_history',
      'GET',
      ENDPOINT_SPECS.order_history.path,
    );
    const limit = Math.min(Math.max(query.limit ?? 20, 1), 50);

    let filtered = [...this.historicalOrders];
    if (query.ticker) {
      const target = query.ticker.toUpperCase();
      filtered = filtered.filter((order) => order.ticker.toUpperCase() === target);
    }

    let startIndex = 0;
    if (query.cursor) {
      const parsed = Number.parseInt(query.cursor, 10);
      if (Number.isNaN(parsed) || parsed < 0) {
        throw mapProviderHttpError(
          {
            status: 400,
            endpointKey: 'order_history',
            bodyText: JSON.stringify({ code: 'INVALID_CURSOR', message: 'Invalid pagination cursor' }),
            nowMs: this.clock().getTime(),
          },
          this.redactor,
        );
      }
      startIndex = parsed;
    }

    const items = filtered.slice(startIndex, startIndex + limit);
    const nextIndex = startIndex + items.length;
    const hasMore = nextIndex < filtered.length;
    const nextCursor = hasMore ? String(nextIndex) : null;
    const nextPagePath = nextCursor
      ? `${ENDPOINT_SPECS.order_history.path}?cursor=${nextCursor}&limit=${limit}${query.ticker ? `&ticker=${encodeURIComponent(query.ticker)}` : ''}`
      : null;

    return {
      data: {
        items,
        nextCursor,
        nextPagePath,
        hasMore,
        limit,
      },
      snapshotTimestampUtc: this.resolveSnapshotTimestamp(),
      rateLimit,
    };
  }

  public async submitDemoOrder(request: DemoOrderSubmissionRequest): Promise<TransportResult<Order>> {
    const endpointKey = this.endpointKeyForOrderType(request.orderType);
    const rateLimit = this.consumeEndpoint(endpointKey, 'POST', request.endpointPath);

    const effectiveAccountType =
      this.faultInjection.overrideAccountType ?? this.accountFixture.accountInfo.accountType;
    if (effectiveAccountType !== 'DEMO_INVEST') {
      throw new UnsupportedOperationError(
        'ISA_ORDER_UNSUPPORTED',
        `Trading 212 API order placement is unsupported for account type "${effectiveAccountType}". Only DEMO_INVEST is permitted.`,
        { accountType: effectiveAccountType, endpointPath: request.endpointPath },
      );
    }

    const instrument = this.instrumentsFixture.instruments.find(
      (item) => item.ticker === request.ticker,
    );
    const nowIso = this.clock().toISOString();

    const createdOrder: Order = {
      id: ++this.nextOrderId,
      clientCorrelationId: request.proposalId,
      ticker: request.ticker,
      type: request.orderType,
      side: request.side,
      status: request.orderType === 'MARKET' ? 'CONFIRMED' : 'NEW',
      quantity: request.quantity,
      filledQuantity: '0.00000000',
      fillPrice: null,
      limitPrice: request.limitPrice,
      stopPrice: request.stopPrice,
      currencyCode: instrument?.currencyCode ?? 'GBP',
      timeValidity: request.timeValidity,
      creationTime: nowIso,
      dateModified: nowIso,
      strategy: 'QUANTITY',
    };

    this.activeOrders.unshift(createdOrder);

    if (this.faultInjection.simulateAmbiguousTimeoutOnNextSubmit) {
      this.faultInjection.simulateAmbiguousTimeoutOnNextSubmit = false;
      throw mapProviderHttpError(
        {
          status: 504,
          endpointKey,
          bodyText: 'Gateway timeout while awaiting broker confirmation',
          nowMs: this.clock().getTime(),
        },
        this.redactor,
      );
    }

    return {
      data: createdOrder,
      snapshotTimestampUtc: nowIso,
      rateLimit,
    };
  }

  public addInstrumentForTesting(instrument: Instrument): void {
    this.instrumentsFixture.instruments.push(instrument);
  }

  private consumeEndpoint(
    endpointKey: Trading212EndpointKey,
    method: 'GET' | 'POST',
    endpointPath: string,
  ) {
    assertEndpointAllowlisted(endpointKey, method, endpointPath);

    if (
      this.faultInjection.injectRawErrorWithSecretOnEndpoint &&
      this.faultInjection.injectRawErrorWithSecretOnEndpoint.endpointKey === endpointKey
    ) {
      const injected = this.faultInjection.injectRawErrorWithSecretOnEndpoint;
      throw mapProviderHttpError(
        {
          status: injected.status,
          endpointKey,
          bodyText: injected.bodyText,
          nowMs: this.clock().getTime(),
        },
        this.redactor,
      );
    }

    if (this.faultInjection.forceRateLimitEndpoint === endpointKey) {
      const retryAfter = this.faultInjection.forceRateLimitRetryAfterSeconds ?? 15;
      const resetEpoch = Math.floor(this.clock().getTime() / 1000) + retryAfter;
      this.quotaManager.syncFromHeaders(endpointKey, {
        'x-ratelimit-limit': String(ENDPOINT_SPECS[endpointKey].limit),
        'x-ratelimit-period': String(ENDPOINT_SPECS[endpointKey].periodSeconds),
        'x-ratelimit-remaining': '0',
        'x-ratelimit-used': String(ENDPOINT_SPECS[endpointKey].limit),
        'x-ratelimit-reset': String(resetEpoch),
      });
      throw mapProviderHttpError(
        {
          status: 429,
          endpointKey,
          bodyText: JSON.stringify({ code: 'TOO_MANY_REQUESTS', message: 'Rate limit exceeded' }),
          headers: { 'x-ratelimit-reset': String(resetEpoch) },
          nowMs: this.clock().getTime(),
        },
        this.redactor,
      );
    }

    const localSnapshot = this.quotaManager.checkAndConsume(endpointKey);
    // Simulate Trading 212 provider x-ratelimit-* response headers
    return this.quotaManager.syncFromHeaders(endpointKey, {
      'x-ratelimit-limit': String(localSnapshot.limit),
      'x-ratelimit-period': String(localSnapshot.periodSeconds),
      'x-ratelimit-remaining': String(localSnapshot.remaining),
      'x-ratelimit-used': String(localSnapshot.used),
      'x-ratelimit-reset': String(localSnapshot.resetAtEpochSeconds),
    });
  }

  private resolveSnapshotTimestamp(): string {
    return this.faultInjection.forceSnapshotTimestampUtc ?? this.clock().toISOString();
  }

  private endpointKeyForOrderType(orderType: DemoOrderSubmissionRequest['orderType']): Trading212EndpointKey {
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

  private readFixture<T>(fixturesDir: string, filename: string): T {
    const filePath = path.join(fixturesDir, filename);
    const content = fs.readFileSync(filePath, 'utf8');
    return JSON.parse(content) as T;
  }
}
