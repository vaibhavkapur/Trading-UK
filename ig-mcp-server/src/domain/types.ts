export type EnvironmentMode = 'offline' | 'demo-rest';
export type ProductType = 'SPREADBET' | 'CFD';
export type InstrumentType =
  | 'INDICES'
  | 'CURRENCIES'
  | 'SHARES'
  | 'COMMODITIES'
  | 'RATES'
  | 'OPT_INDICES'
  | 'UNKNOWN';

export type MarketStatus =
  | 'TRADEABLE'
  | 'CLOSED'
  | 'OFFLINE'
  | 'SUSPENDED'
  | 'EDITS_ONLY'
  | 'ON_AUCTION'
  | 'ON_AUCTION_NO_EDITS';

export type Direction = 'BUY' | 'SELL';
export type ExecutionIntent = 'DEMO' | 'PAPER';
export type QuoteFreshnessState = 'FRESH' | 'STALE_WARNING' | 'STALE' | 'FUTURE_SKEW' | 'MISSING';

export interface DealingRules {
  minDealSize: string;
  maxDealSize: string;
  sizeStepIncrement: string;
  minNormalStopOrLimitDistance: string;
  minControlledRiskStopDistance: string;
  maxStopOrLimitDistance: string;
  minStepDistance: string;
  stopDistanceUnit: 'POINTS' | 'PERCENTAGE';
  marketOrderPreference: string;
}

export interface QuoteFreshnessAnnotation {
  state: QuoteFreshnessState;
  quoteAgeMs: number | null;
  maxQuoteAgeMs: number;
  evaluatedAtUtc: string;
  quoteTimestampUtc: string | null;
  source: 'REST' | 'STREAM_CACHE' | 'OFFLINE_FIXTURE';
}

export interface MarketSummary {
  epic: string;
  marketId: string;
  instrumentName: string;
  instrumentType: InstrumentType;
  productType: ProductType;
  expiry: string;
  currencyCode: string;
  marketStatus: MarketStatus;
  bid: string | null;
  offer: string | null;
  mid: string | null;
  spread: string | null;
  netChange: string | null;
  percentageChange: string | null;
  updateTimeUtc: string | null;
  freshness: QuoteFreshnessAnnotation;
  streamingPricesAvailable: boolean;
}

export interface MarketDetails extends MarketSummary {
  high: string | null;
  low: string | null;
  scalingFactor: string;
  lotSize: string;
  contractSize: string;
  valueOfOnePip: string;
  marginFactor: string;
  dealingRules: DealingRules;
  tradingHoursNote: string;
}

export interface AccountSummary {
  accountId: string;
  accountName: string;
  accountType: string;
  environment: 'OFFLINE_DEMO' | 'IG_DEMO_REST';
  currency: string;
  balance: string;
  deposit: string;
  profitLoss: string;
  available: string;
}

export interface PositionRecord {
  dealId: string;
  dealReference: string;
  epic: string;
  instrumentName: string;
  productType: ProductType;
  direction: Direction;
  size: string;
  openLevel: string;
  currentLevel: string;
  stopLevel: string | null;
  limitLevel: string | null;
  currency: string;
  contractSize: string;
  valueOfOnePip: string;
  marginFactor: string;
  controlledRisk: boolean;
  createdDateUtc: string;
}

export interface PositionMetrics extends PositionRecord {
  notionalExposureGbp: string;
  requiredMarginGbp: string;
  unrealizedPnlGbp: string;
  maxLossToStopGbp: string | null;
}

export interface PositionsSnapshot {
  account: AccountSummary;
  positions: PositionMetrics[];
  aggregate: {
    positionCount: number;
    grossExposureGbp: string;
    netExposureGbp: string;
    totalMarginUsedGbp: string;
    marginUtilizationPct: string;
    totalUnrealizedPnlGbp: string;
    totalDefinedStopRiskGbp: string;
  };
  asOfUtc: string;
}

export interface ClientSentimentResult {
  marketId: string;
  available: boolean;
  longPositionPercentage: number | null;
  shortPositionPercentage: number | null;
  relatedMarketIds: string[];
  reason?: string;
  retrievedAtUtc: string;
}

export interface SizingBreakdown {
  productType: ProductType;
  currency: string;
  referenceEntryPrice: string;
  stopLevel: string;
  limitLevel: string | null;
  stopDistancePoints: string;
  limitDistancePoints: string | null;
  size: string;
  contractSize: string;
  valueOfOnePip: string;
  riskPerPointGbp: string;
  maxLossGbp: string;
  notionalExposureGbp: string;
  requiredMarginGbp: string;
  rewardToRiskRatio: string | null;
  roundingMode: 'HALF_EVEN';
}

export interface PolicyCheckResult {
  ruleId: string;
  passed: boolean;
  severity: 'BLOCK' | 'WARN';
  message: string;
  measured?: string;
  limit?: string;
}

export type ProposalStatus =
  | 'AWAITING_TRUSTED_APPROVAL'
  | 'REJECTED_BY_POLICY'
  | 'EXPIRED'
  | 'EXECUTED_CONFIRMED'
  | 'EXECUTION_REJECTED_BY_BROKER'
  | 'EXECUTION_AMBIGUOUS_RECONCILE_REQUIRED';

export interface DemoProposalRequest {
  intent: ExecutionIntent;
  epic: string;
  direction: Direction;
  size: string;
  stopDistancePoints: string;
  limitDistancePoints?: string;
  guaranteedStop?: boolean;
  rationale: string;
  correlationId?: string;
}

export interface DemoOrderProposal {
  proposalId: string;
  correlationId: string;
  configVersion: string;
  status: ProposalStatus;
  intent: ExecutionIntent;
  epic: string;
  instrumentName: string;
  productType: ProductType;
  direction: Direction;
  currency: string;
  guaranteedStop: boolean;
  rationale: string;
  quotedBid: string | null;
  quotedOffer: string | null;
  quoteTimestampUtc: string | null;
  marketStatusAtProposal: MarketStatus;
  sizing: SizingBreakdown | null;
  policyChecks: PolicyCheckResult[];
  approvedToSubmitByPolicy: boolean;
  canonicalHash: string;
  createdAtUtc: string;
  expiresAtUtc: string;
  requiresExternalTrustedApproval: true;
  dealReference?: string;
  dealId?: string;
  confirmationStatus?: DealConfirmationStatus;
  confirmationReason?: string;
}

export interface TrustedApprovalAttestation {
  proposalId: string;
  canonicalHash: string;
  approverId: string;
  approvedAtUtc: string;
  expiresAtUtc: string;
  signature: string;
}

export type DealConfirmationStatus = 'ACCEPTED' | 'REJECTED' | 'UNKNOWN';

export interface BrokerDealSubmission {
  dealReference: string;
  submittedAtUtc: string;
  transportStatus: 'SUBMITTED' | 'AMBIGUOUS_TIMEOUT';
}

export interface DealConfirmation {
  dealReference: string;
  dealId: string | null;
  epic: string | null;
  dealStatus: DealConfirmationStatus;
  status: 'OPEN' | 'AMENDED' | 'DELETED' | 'FULLY_CLOSED' | 'PARTIALLY_CLOSED' | 'REJECTED' | 'UNKNOWN';
  reason: string;
  direction: Direction | null;
  size: string | null;
  level: string | null;
  stopLevel: string | null;
  limitLevel: string | null;
  confirmedAtUtc: string;
}

export interface QuoteTick {
  epic: string;
  bid: string;
  offer: string;
  marketStatus: MarketStatus;
  marketUpdateTimeUtc: string;
  receivedAtUtc: string;
  source: 'STREAM_CACHE' | 'REST' | 'OFFLINE_FIXTURE';
}
