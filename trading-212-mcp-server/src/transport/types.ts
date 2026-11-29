import {
  AccountCash,
  AccountInfo,
  Instrument,
  Order,
  OrderHistoryPage,
  OrderSide,
  OrderType,
  RateLimitSnapshot,
  TimeValidity,
} from '../domain/types.js';

export interface RawPosition {
  readonly ticker: string;
  readonly quantity: string;
  readonly averagePrice: string;
  readonly currentPrice: string;
  readonly currencyCode: string;
  readonly ppl: string;
  readonly fxPpl: string;
  readonly initialFillDate: string;
  readonly frontend: string;
  readonly maxBuy: string;
  readonly maxSell: string;
  readonly pieQuantity: string;
}

export interface TransportResult<T> {
  readonly data: T;
  readonly snapshotTimestampUtc: string;
  readonly rateLimit: RateLimitSnapshot;
}

export interface OrderHistoryQuery {
  readonly cursor?: string;
  readonly limit?: number;
  readonly ticker?: string;
}

export interface DemoOrderSubmissionRequest {
  readonly correlationId: string;
  readonly proposalId: string;
  readonly ticker: string;
  readonly side: OrderSide;
  readonly orderType: OrderType;
  readonly quantity: string;
  readonly limitPrice: string | null;
  readonly stopPrice: string | null;
  readonly timeValidity: TimeValidity;
  readonly endpointPath: string;
}

/**
 * Transport abstraction separating domain logic from offline fixtures and optional demo HTTP calls.
 */
export interface Trading212Transport {
  readonly mode: 'offline_fixture' | 'external_demo';
  readonly baseUrl: string;

  getInstruments(): Promise<TransportResult<readonly Instrument[]>>;
  getAccountInfo(): Promise<TransportResult<AccountInfo>>;
  getAccountCash(): Promise<TransportResult<AccountCash>>;
  getPositions(): Promise<TransportResult<readonly RawPosition[]>>;
  getActiveOrders(): Promise<TransportResult<readonly Order[]>>;
  getOrderHistory(query: OrderHistoryQuery): Promise<TransportResult<OrderHistoryPage>>;
  submitDemoOrder(request: DemoOrderSubmissionRequest): Promise<TransportResult<Order>>;
}
