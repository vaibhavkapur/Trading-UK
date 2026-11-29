/**
 * Domain models and contracts for the Trading 212 MCP Server.
 * All timestamps use UTC ISO-8601 strings; market session references use Europe/London.
 * All financial quantities and prices are serialized as exact fixed-scale decimal strings.
 */

export type AccountType =
  | 'DEMO_INVEST'
  | 'LIVE_INVEST'
  | 'ISA'
  | 'DEMO_CFD'
  | 'LIVE_CFD'
  | 'UNKNOWN';

export type OrderSide = 'BUY' | 'SELL';
export type OrderType = 'MARKET' | 'LIMIT' | 'STOP' | 'STOP_LIMIT';
export type TimeValidity = 'DAY' | 'GTC';
export type OrderStatus =
  | 'NEW'
  | 'LOCAL'
  | 'UNCONFIRMED'
  | 'CONFIRMED'
  | 'PARTIALLY_FILLED'
  | 'FILLED'
  | 'CANCELLED'
  | 'REJECTED'
  | 'REPLACED';

export type Trading212EndpointKey =
  | 'instruments'
  | 'account_cash'
  | 'account_info'
  | 'positions'
  | 'active_orders'
  | 'order_history'
  | 'place_market_order'
  | 'place_limit_order'
  | 'place_stop_order'
  | 'place_stop_limit_order';

export interface EndpointRateLimitSpec {
  readonly key: Trading212EndpointKey;
  readonly method: 'GET' | 'POST';
  readonly path: string;
  readonly limit: number;
  readonly periodSeconds: number;
  readonly demoOnlyExecution: boolean;
}

export interface RateLimitSnapshot {
  readonly endpointKey: Trading212EndpointKey;
  readonly limit: number;
  readonly periodSeconds: number;
  readonly remaining: number;
  readonly used: number;
  readonly resetAtEpochSeconds: number;
  readonly resetAtUtc: string;
  readonly source: 'provider_headers' | 'local_quota_tracker';
}

export interface PollingGuidance {
  readonly streamingSupported: false;
  readonly deliveryMechanism: 'polling_with_cursor';
  readonly recommendedMinIntervalMs: number;
  readonly note: string;
}

export interface Instrument {
  readonly ticker: string;
  readonly type: 'ETF' | 'STOCK' | 'ADR' | 'REIT' | string;
  readonly workingScheduleId: number;
  readonly isin: string;
  readonly currencyCode: string;
  readonly name: string;
  readonly shortName: string;
  readonly maxOpenQuantity: string;
  readonly minTradeQuantity: string;
  readonly addedOn: string;
  readonly extendedHours: boolean;
  readonly referencePrice?: string;
  readonly isaEligible?: boolean;
}

export interface AccountInfo {
  readonly id: number;
  readonly currencyCode: string;
  readonly accountType: AccountType;
}

export interface AccountCash {
  readonly free: string;
  readonly total: string;
  readonly ppl: string;
  readonly result: string;
  readonly invested: string;
  readonly pieCash: string;
  readonly blocked: string;
}

export interface AccountSummary {
  readonly account: AccountInfo;
  readonly cash: AccountCash;
  readonly snapshotTimestampUtc: string;
  readonly executionEligible: boolean;
  readonly executionEligibilityReason: string;
}

export interface Position {
  readonly ticker: string;
  readonly quantity: string;
  readonly averagePrice: string;
  readonly currentPrice: string;
  readonly currencyCode: string;
  readonly marketValueGbp: string;
  readonly costBasisGbp: string;
  readonly unrealizedPnlGbp: string;
  readonly ppl: string;
  readonly fxPpl: string;
  readonly initialFillDate: string;
  readonly frontend: string;
  readonly maxBuy: string;
  readonly maxSell: string;
  readonly pieQuantity: string;
}

export interface Order {
  readonly id: number;
  readonly clientCorrelationId?: string;
  readonly ticker: string;
  readonly type: OrderType;
  readonly side: OrderSide;
  readonly status: OrderStatus;
  readonly quantity: string;
  readonly filledQuantity: string;
  readonly fillPrice: string | null;
  readonly limitPrice: string | null;
  readonly stopPrice: string | null;
  readonly currencyCode: string;
  readonly timeValidity: TimeValidity;
  readonly creationTime: string;
  readonly dateModified?: string;
  readonly strategy: 'QUANTITY' | 'VALUE';
}

export interface OrderHistoryPage {
  readonly items: readonly Order[];
  readonly nextCursor: string | null;
  readonly nextPagePath: string | null;
  readonly hasMore: boolean;
  readonly limit: number;
}

export type ProposalStatus =
  | 'PENDING_EXTERNAL_APPROVAL'
  | 'EXECUTED'
  | 'EXPIRED'
  | 'CANCELLED'
  | 'REJECTED'
  | 'SUBMISSION_AMBIGUOUS';

export interface CanonicalProposalPayload {
  readonly schemaVersion: '1';
  readonly proposalId: string;
  readonly correlationId: string;
  readonly configVersion: string;
  readonly accountId: number;
  readonly accountType: AccountType;
  readonly targetBaseUrl: string;
  readonly targetEndpointPath: string;
  readonly ticker: string;
  readonly side: OrderSide;
  readonly orderType: OrderType;
  readonly quantity: string;
  readonly limitPrice: string | null;
  readonly stopPrice: string | null;
  readonly timeValidity: TimeValidity;
  readonly quoteCurrencyCode: string;
  readonly referencePrice: string;
  readonly estimatedNotionalGbp: string;
  readonly roundingMode: 'HALF_EVEN';
  readonly dataSnapshotTimestampUtc: string;
  readonly createdAtUtc: string;
  readonly expiresAtUtc: string;
}

export interface OrderProposal {
  readonly payload: CanonicalProposalPayload;
  readonly proposalDigest: string;
  status: ProposalStatus;
  executedOrderId?: number;
  approvedBy?: string;
  approvedAtUtc?: string;
  executedAtUtc?: string;
  ambiguityReason?: string;
  lastReconciliationAtUtc?: string;
}

export interface ApprovalToken {
  readonly version: '1';
  readonly proposalId: string;
  readonly proposalDigest: string;
  readonly approverId: string;
  readonly reason: string;
  readonly issuedAtUtc: string;
  readonly expiresAtUtc: string;
  readonly nonce: string;
  readonly signature: string;
}

export interface ApprovalExecutionResult {
  readonly proposalId: string;
  readonly proposalDigest: string;
  readonly status: 'EXECUTED' | 'RECONCILED_EXISTING';
  readonly order: Order;
  readonly approvedBy: string;
  readonly executedAtUtc: string;
  readonly correlationId: string;
  readonly reconciledBeforeRetry: boolean;
}

export interface ToolEnvelope<T> {
  readonly ok: true;
  readonly correlationId: string;
  readonly configVersion: string;
  readonly timestampUtc: string;
  readonly dataTrust: 'UNTRUSTED_EXTERNAL_PROVIDER_DATA' | 'LOCAL_WORKFLOW_STATE';
  readonly data: T;
  readonly rateLimit?: RateLimitSnapshot | readonly RateLimitSnapshot[];
  readonly pollingGuidance?: PollingGuidance;
}

export interface ToolErrorEnvelope {
  readonly ok: false;
  readonly correlationId: string;
  readonly configVersion: string;
  readonly timestampUtc: string;
  readonly error: {
    readonly code: string;
    readonly category:
      | 'VALIDATION'
      | 'SECURITY'
      | 'APPROVAL'
      | 'RATE_LIMIT'
      | 'UNSUPPORTED_OPERATION'
      | 'STALE_DATA'
      | 'PROVIDER'
      | 'RECONCILIATION'
      | 'INTERNAL';
    readonly message: string;
    readonly retryable: boolean;
    readonly retryAfterSeconds?: number;
    readonly details?: Record<string, unknown>;
  };
}
