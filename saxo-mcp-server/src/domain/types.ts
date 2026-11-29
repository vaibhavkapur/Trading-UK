import { z } from 'zod';

export const ASSET_TYPES = [
  'Stock',
  'Etf',
  'FxSpot',
  'Bond',
  'CfdOnStock',
  'CfdOnIndex',
  'CfdOnFutures',
  'StockOption',
  'FxForwards',
] as const;

export const AssetTypeSchema = z.enum(ASSET_TYPES);
export type AssetType = z.infer<typeof AssetTypeSchema>;

export const EnvironmentSchema = z.literal('SIM');
export type SaxoEnvironment = z.infer<typeof EnvironmentSchema>;

export const ExecutionIntentSchema = z.literal('SIM_DEMO');
export type ExecutionIntent = z.infer<typeof ExecutionIntentSchema>;

export const OrderBuySellSchema = z.enum(['Buy', 'Sell']);
export type OrderBuySell = z.infer<typeof OrderBuySellSchema>;

export const OrderTypeSchema = z.enum(['Market', 'Limit']);
export type OrderType = z.infer<typeof OrderTypeSchema>;

export const OrderDurationTypeSchema = z.enum([
  'DayOrder',
  'GoodTillCancel',
  'ImmediateOrCancel',
]);
export type OrderDurationType = z.infer<typeof OrderDurationTypeSchema>;

export const DecimalStringSchema = z
  .string()
  .trim()
  .regex(/^[+-]?(?:\d+\.?\d*|\.\d+)$/, 'Must be a valid base-10 decimal string');

export const PositiveDecimalStringSchema = z
  .string()
  .trim()
  .regex(/^(?:\d+\.?\d*|\.\d+)$/, 'Must be a positive base-10 decimal string')
  .refine((v) => Number(v) > 0, 'Must be strictly greater than zero');

export const InstrumentIdentitySchema = z.object({
  uic: z.number().int().positive(),
  assetType: AssetTypeSchema,
});
export type InstrumentIdentity = z.infer<typeof InstrumentIdentitySchema>;

export type QuoteEntitlement =
  | 'DELAYED_SIM'
  | 'SIM_INDICATIVE'
  | 'NONE'
  | 'UNAVAILABLE_IN_SIM';

export interface Instrument {
  uic: number;
  assetType: AssetType;
  symbol: string;
  description: string;
  currency: string;
  baseCurrency?: string;
  quoteCurrency?: string;
  exchangeId: string;
  exchangeCountry: string;
  tickSize: string;
  lotSize: string;
  pricePrecision: number;
  quantityPrecision: number;
  tradableAs: AssetType[];
  quoteEntitlement: QuoteEntitlement;
  marketSessionTz: string;
}

export interface SimSupportStatus {
  realtimeExchangeQuotes: string;
  delayedIndicativeQuotes: string;
  historicalPerformanceReporting: string;
  taxAndCorporateActionStatements: string;
  streamingSubscriptions: string;
  notes: string;
}

export interface Account {
  accountKey: string;
  accountId: string;
  clientKey: string;
  displayName: string;
  accountType: string;
  environment: SaxoEnvironment;
  currency: string;
  active: boolean;
  cashBalance: string;
  totalValue: string;
  marginAvailableForTrading: string;
  marginUsedByCurrentPositions: string;
  unrealizedMarginProfitLoss: string;
  collateralAvailable: string;
  currencyPrecision: number;
  simSupport: SimSupportStatus;
}

export interface RawPosition {
  positionId: string;
  accountKey: string;
  uic: number;
  assetType: AssetType;
  symbol: string;
  amount: string;
  averageOpenPrice: string;
  currency: string;
  openTimestampUtc: string;
}

export interface EnrichedPosition extends RawPosition {
  costBasisInstrumentCurrency: string;
  costBasisGbp: string;
  quoteStatus: 'AVAILABLE' | 'UNAVAILABLE';
  markPrice: string | null;
  marketValueInstrumentCurrency: string | null;
  marketValueGbp: string | null;
  unrealizedPnlInstrumentCurrency: string | null;
  unrealizedPnlGbp: string | null;
  quoteUnavailableReason?: string;
  quoteTimestampUtc?: string;
  quoteAgeSeconds?: number;
}

export type QuoteUnavailableReason =
  | 'NO_SIM_FEED'
  | 'MISSING_ENTITLEMENT'
  | 'MARKET_CLOSED'
  | 'FEED_ERROR'
  | 'NOT_SUPPORTED_IN_SIM';

export interface AvailableQuote {
  uic: number;
  assetType: AssetType;
  symbol: string;
  status: 'AVAILABLE';
  priceTypeBid: string;
  priceTypeAsk: string;
  bid: string;
  ask: string;
  mid: string;
  spread: string;
  currency: string;
  delayedByMinutes: number;
  marketState: string;
  quoteTimestampUtc: string;
  quoteAgeSeconds: number;
  isStale: boolean;
  maxQuoteAgeSeconds: number;
}

export interface UnavailableQuote {
  uic: number;
  assetType: AssetType;
  symbol: string;
  status: 'UNAVAILABLE';
  unavailableReason: QuoteUnavailableReason;
  message: string;
  currency: string;
  marketState: string;
  checkedAtUtc: string;
}

export type Quote = AvailableQuote | UnavailableQuote;

export type ProposalStatus =
  | 'PENDING_APPROVAL'
  | 'APPROVED'
  | 'SUBMITTED'
  | 'RECONCILIATION_REQUIRED'
  | 'REJECTED'
  | 'EXPIRED'
  | 'FAILED';

export interface OrderProposalInput {
  accountKey: string;
  uic: number;
  assetType: AssetType;
  buySell: OrderBuySell;
  orderType: OrderType;
  amount: string;
  limitPrice?: string;
  durationType: OrderDurationType;
  intent: ExecutionIntent;
  ttlSeconds?: number;
  externalReference?: string;
  rationale?: string;
}

export interface OrderProposal {
  proposalId: string;
  correlationId: string;
  configVersion: string;
  environment: SaxoEnvironment;
  intent: ExecutionIntent;
  accountKey: string;
  uic: number;
  assetType: AssetType;
  symbol: string;
  buySell: OrderBuySell;
  orderType: OrderType;
  amount: string;
  limitPrice: string | null;
  referencePrice: string | null;
  referencePriceSource: 'LIVE_SIM_QUOTE' | 'LIMIT_PRICE' | 'UNAVAILABLE';
  estimatedNotionalInstrumentCurrency: string;
  instrumentCurrency: string;
  estimatedNotionalGbp: string;
  durationType: OrderDurationType;
  externalReference: string;
  rationale: string | null;
  createdAtUtc: string;
  expiresAtUtc: string;
  quoteTimestampUtc: string | null;
  quoteAgeSecondsAtProposal: number | null;
  payloadHash: string;
  status: ProposalStatus;
  approvalRequired: true;
  approvalNotice: string;
  brokerOrderId?: string;
  submittedAtUtc?: string;
  reconciliationNote?: string;
  lastError?: string;
}

export interface ApprovalReceipt {
  proposalId: string;
  payloadHash: string;
  approverId: string;
  approvedAtUtc: string;
  expiresAtUtc: string;
  environment: SaxoEnvironment;
  reason?: string;
  signature: string;
}

export interface BrokerOrderRequest {
  accountKey: string;
  uic: number;
  assetType: AssetType;
  buySell: OrderBuySell;
  orderType: OrderType;
  amount: string;
  limitPrice?: string;
  durationType: OrderDurationType;
  externalReference: string;
  correlationId: string;
}

export interface BrokerOrderRecord {
  orderId: string;
  externalReference: string;
  accountKey: string;
  uic: number;
  assetType: AssetType;
  buySell: OrderBuySell;
  orderType: OrderType;
  amount: string;
  limitPrice: string | null;
  status: 'Working' | 'Filled' | 'Rejected' | 'Cancelled';
  environment: SaxoEnvironment;
  placedAtUtc: string;
}

export interface Clock {
  now(): Date;
}

export class SystemClock implements Clock {
  public now(): Date {
    return new Date();
  }
}

export class FixedClock implements Clock {
  private currentMs: number;

  public constructor(isoOrDate: string | Date) {
    this.currentMs = typeof isoOrDate === 'string' ? Date.parse(isoOrDate) : isoOrDate.getTime();
    if (Number.isNaN(this.currentMs)) {
      throw new Error(`Invalid FixedClock timestamp: ${String(isoOrDate)}`);
    }
  }

  public now(): Date {
    return new Date(this.currentMs);
  }

  public advanceSeconds(seconds: number): void {
    this.currentMs += seconds * 1000;
  }

  public set(isoOrDate: string | Date): void {
    this.currentMs = typeof isoOrDate === 'string' ? Date.parse(isoOrDate) : isoOrDate.getTime();
  }
}
