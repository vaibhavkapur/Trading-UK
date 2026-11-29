export type DomainErrorCode =
  | 'PRACTICE_HOST_VIOLATION'
  | 'LIVE_ENDPOINT_FORBIDDEN'
  | 'MISSING_PRACTICE_CREDENTIALS'
  | 'CONFIG_VALIDATION_ERROR'
  | 'INSTRUMENT_NOT_FOUND'
  | 'INVALID_UNIT_SIGN'
  | 'INVALID_UNIT_PRECISION'
  | 'INVALID_PRICE_PRECISION'
  | 'INVALID_ORDER_SIZE'
  | 'INVALID_INTENT'
  | 'MARKET_CLOSED'
  | 'STALE_QUOTE'
  | 'FX_CONVERSION_UNAVAILABLE'
  | 'RISK_LIMIT_EXCEEDED'
  | 'MODEL_APPROVAL_FORBIDDEN'
  | 'APPROVAL_EXPIRED'
  | 'APPROVAL_INVALID'
  | 'PROPOSAL_NOT_FOUND'
  | 'PROPOSAL_STATE_INVALID'
  | 'AMBIGUOUS_SUBMISSION_REQUIRES_RECONCILIATION'
  | 'STREAM_GAP_DETECTED'
  | 'TRANSPORT_ERROR';

export class DomainError extends Error {
  readonly code: DomainErrorCode;
  readonly details: Record<string, unknown>;

  constructor(code: DomainErrorCode, message: string, details: Record<string, unknown> = {}) {
    super(message);
    this.name = 'DomainError';
    this.code = code;
    this.details = details;
  }
}

export interface RiskLimitsConfig {
  maxSingleOrderNotionalGbp: string;
  maxGrossExposureGbp: string;
  maxNetCurrencyExposureGbp: string;
  maxMarginUtilizationPct: string;
  maxRiskPerTradePct: string;
  maxSpreadPips: string;
}

export interface ServerConfig {
  configVersion: string;
  mode: 'fixture' | 'practice-http';
  environment: 'practice';
  restBaseUrl: string;
  streamBaseUrl: string;
  accountId: string;
  accountCurrency: string;
  quoteMaxAgeMs: number;
  proposalTtlMs: number;
  fixtureDir: string;
  riskLimits: RiskLimitsConfig;
}

export interface InstrumentSpec {
  name: string;
  type: 'CURRENCY' | 'METAL' | 'CFD';
  displayName: string;
  baseCurrency: string;
  quoteCurrency: string;
  pipLocation: number;
  displayPrecision: number;
  tradeUnitsPrecision: number;
  minimumTradeSize: string;
  maximumOrderUnits: string;
  marginRate: string;
}

export interface PriceQuote {
  instrument: string;
  time: string;
  bid: string;
  ask: string;
  mid: string;
  spreadPips: string;
  tradeable: boolean;
  status: 'tradeable' | 'non-tradeable' | 'invalid';
  ageMs?: number;
  stale?: boolean;
  source: 'fixture' | 'practice-rest' | 'practice-stream' | 'cache';
}

export interface PositionRecord {
  instrument: string;
  units: string;
  averagePrice: string;
  openedAt: string;
  tradeId: string;
}

export interface AccountSnapshot {
  accountId: string;
  alias: string;
  currency: string;
  balance: string;
  marginRate: string;
  lastTransactionID: string;
  asOf: string;
  positions: PositionRecord[];
}

export interface TransactionRecord {
  id: string;
  time: string;
  type: string;
  instrument?: string;
  units?: string;
  price?: string;
  pl?: string;
  accountBalance: string;
  reason?: string;
  clientOrderId?: string;
  comment?: string;
}

export interface TransactionDeltaResponse {
  accountId: string;
  sinceTransactionID: string;
  lastTransactionID: string;
  transactions: TransactionRecord[];
  gapDetected: boolean;
  missingTransactionIDs: string[];
  snapshotRefreshed: boolean;
  refreshedAccount?: AccountSnapshot;
}

export interface ConversionPath {
  fromCurrency: string;
  toCurrency: string;
  rate: string;
  method: 'IDENTITY' | 'DIRECT' | 'INVERSE' | 'TRIANGULATED_USD';
  viaInstruments: string[];
}

export interface PositionExposure {
  instrument: string;
  side: 'LONG' | 'SHORT';
  units: string;
  baseCurrency: string;
  quoteCurrency: string;
  averagePrice: string;
  markPrice: string;
  midPrice: string;
  baseAmount: string;
  quoteAmount: string;
  notionalAccountCcy: string;
  quoteLegAccountCcy: string;
  triangulationBasisAccountCcy: string;
  unrealizedPlQuoteCcy: string;
  unrealizedPlAccountCcy: string;
  marginRequiredAccountCcy: string;
  conversionPath: ConversionPath;
}

export interface CurrencyExposureSummary {
  currency: string;
  netCurrencyAmount: string;
  grossCurrencyAmount: string;
  netAccountCcyEquivalent: string;
  grossAccountCcyEquivalent: string;
  contributingInstruments: string[];
}

export interface ExposureReconciliation {
  reconciled: boolean;
  accountCurrency: string;
  balanceAccountCcy: string;
  totalUnrealizedPlAccountCcy: string;
  navAccountCcy: string;
  grossPositionNotionalAccountCcy: string;
  sumOfNetCurrencyEquivalentsAccountCcy: string;
  triangulationResidualAccountCcy: string;
  toleranceAccountCcy: string;
  marginUsedAccountCcy: string;
  marginAvailableAccountCcy: string;
  marginUtilizationPct: string;
}

export interface ExposureReport {
  accountId: string;
  accountCurrency: string;
  asOf: string;
  lastTransactionID: string;
  positions: PositionExposure[];
  currencyExposures: CurrencyExposureSummary[];
  reconciliation: ExposureReconciliation;
}

export type OrderSide = 'BUY' | 'SELL';
export type PracticeOrderIntent = 'PRACTICE_DEMO';
export type ProposalOrderType = 'MARKET' | 'LIMIT';
export type ProposalStatus =
  | 'PENDING_HUMAN_APPROVAL'
  | 'SUBMITTED_AMBIGUOUS'
  | 'FILLED'
  | 'REJECTED'
  | 'EXPIRED';

export interface RiskCalculationResult {
  instrument: string;
  accountCurrency: string;
  side: OrderSide;
  units: string;
  entryPrice: string;
  stopLossPrice?: string;
  pipSize: string;
  pipValueQuoteCcy: string;
  pipValueAccountCcy: string;
  notionalAccountCcy: string;
  marginRequiredAccountCcy: string;
  stopDistancePips?: string;
  riskAmountAccountCcy?: string;
  riskPctOfNav?: string;
  conversionPath: ConversionPath;
  roundingPolicy: string;
}

export interface PreTradeCheckResult {
  name: string;
  passed: boolean;
  observed: string;
  limit: string;
  detail: string;
}

export interface PracticeProposal {
  proposalId: string;
  correlationId: string;
  clientOrderId: string;
  configVersion: string;
  environment: 'practice';
  intent: PracticeOrderIntent;
  accountId: string;
  instrument: string;
  side: OrderSide;
  units: string;
  orderType: ProposalOrderType;
  referencePrice: string;
  limitPrice?: string;
  stopLossPrice?: string;
  takeProfitPrice?: string;
  createdAt: string;
  expiresAt: string;
  status: ProposalStatus;
  proposalHash: string;
  riskSummary: RiskCalculationResult;
  preTradeExposureGbp: string;
  postTradeExposureGbp: string;
  preTradeMarginUtilizationPct: string;
  postTradeMarginUtilizationPct: string;
  checks: PreTradeCheckResult[];
  approvalInstructions: string;
  filledTransactionId?: string;
  fillPrice?: string;
}

export interface HumanApprovalProof {
  proposalId: string;
  proposalHash: string;
  approverId: string;
  approverType: 'HUMAN_OPERATOR' | 'MODEL' | 'AGENT' | 'AUTO';
  approvedAt: string;
  expiresAt: string;
  signature: string;
}

export interface ProposalSubmissionResult {
  proposalId: string;
  correlationId: string;
  clientOrderId: string;
  status: 'FILLED' | 'RECONCILED_ALREADY_FILLED';
  transactionId: string;
  fillPrice: string;
  units: string;
  reconciled: boolean;
  postSubmissionExposure: ExposureReport;
}

export interface ReconciliationResult {
  correlationId: string;
  timestampUtc: string;
  previousLastTransactionID: string;
  refreshedLastTransactionID: string;
  gapDetected: boolean;
  missingTransactionIDs: string[];
  recoveredTransactions: TransactionRecord[];
  matchedClientOrderIds: string[];
  exposure: ExposureReport;
}

export interface AuditEntry {
  timestampUtc: string;
  correlationId: string;
  configVersion: string;
  action: string;
  outcome: 'OK' | 'REJECTED' | 'WARNING' | 'ERROR';
  details: Record<string, unknown>;
}

export type Clock = () => Date;
