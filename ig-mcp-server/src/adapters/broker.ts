import { Decimal } from '../domain/decimal.js';
import type {
  BrokerDealSubmission,
  ClientSentimentResult,
  DealConfirmation,
  Direction,
  MarketDetails,
  MarketSummary,
  PositionsSnapshot,
  QuoteFreshnessAnnotation,
} from '../domain/types.js';
import type { AppConfig } from '../config/loader.js';

export interface BrokerDealRequest {
  epic: string;
  direction: Direction;
  size: string;
  currencyCode: string;
  expiry: string;
  orderType: 'MARKET';
  stopDistance: string;
  limitDistance?: string;
  guaranteedStop: boolean;
  forceOpen: boolean;
  dealReference: string;
}

export interface IgBrokerAdapter {
  readonly adapterName: string;
  readonly environment: 'OFFLINE_DEMO' | 'IG_DEMO_REST';
  searchMarkets(searchTerm: string, limit?: number): Promise<MarketSummary[]>;
  getMarket(epic: string): Promise<MarketDetails | null>;
  getPositions(): Promise<PositionsSnapshot>;
  getSentiment(marketId: string): Promise<ClientSentimentResult>;
  submitDemoPosition(request: BrokerDealRequest): Promise<BrokerDealSubmission>;
  getDealConfirmation(dealReference: string): Promise<DealConfirmation>;
}

export function annotateQuoteFreshness(
  quoteTimestampUtc: string | null,
  evaluatedAtMs: number,
  freshnessConfig: AppConfig['quoteFreshness'],
  source: QuoteFreshnessAnnotation['source'],
): QuoteFreshnessAnnotation {
  const evaluatedAtUtc = new Date(evaluatedAtMs).toISOString();
  if (!quoteTimestampUtc) {
    return {
      state: 'MISSING',
      quoteAgeMs: null,
      maxQuoteAgeMs: freshnessConfig.maxQuoteAgeMs,
      evaluatedAtUtc,
      quoteTimestampUtc: null,
      source,
    };
  }

  const parsedMs = Date.parse(quoteTimestampUtc);
  if (Number.isNaN(parsedMs)) {
    return {
      state: 'MISSING',
      quoteAgeMs: null,
      maxQuoteAgeMs: freshnessConfig.maxQuoteAgeMs,
      evaluatedAtUtc,
      quoteTimestampUtc,
      source,
    };
  }

  const ageMs = evaluatedAtMs - parsedMs;
  if (ageMs < -freshnessConfig.maxFutureSkewMs) {
    return {
      state: 'FUTURE_SKEW',
      quoteAgeMs: ageMs,
      maxQuoteAgeMs: freshnessConfig.maxQuoteAgeMs,
      evaluatedAtUtc,
      quoteTimestampUtc,
      source,
    };
  }

  const clampedAgeMs = Math.max(0, ageMs);
  if (clampedAgeMs > freshnessConfig.maxQuoteAgeMs) {
    return {
      state: 'STALE',
      quoteAgeMs: clampedAgeMs,
      maxQuoteAgeMs: freshnessConfig.maxQuoteAgeMs,
      evaluatedAtUtc,
      quoteTimestampUtc,
      source,
    };
  }

  if (clampedAgeMs > freshnessConfig.staleWarningMs) {
    return {
      state: 'STALE_WARNING',
      quoteAgeMs: clampedAgeMs,
      maxQuoteAgeMs: freshnessConfig.maxQuoteAgeMs,
      evaluatedAtUtc,
      quoteTimestampUtc,
      source,
    };
  }

  return {
    state: 'FRESH',
    quoteAgeMs: clampedAgeMs,
    maxQuoteAgeMs: freshnessConfig.maxQuoteAgeMs,
    evaluatedAtUtc,
    quoteTimestampUtc,
    source,
  };
}

export function computeMidAndSpread(
  bid: string | null,
  offer: string | null,
): { mid: string | null; spread: string | null } {
  if (!bid || !offer) {
    return { mid: null, spread: null };
  }
  const bidDec = Decimal.parse(bid);
  const offerDec = Decimal.parse(offer);
  const two = Decimal.parse('2');
  const mid = bidDec.add(offerDec).div(two);
  const spread = offerDec.sub(bidDec);
  return {
    mid: mid.toString(),
    spread: spread.toString(),
  };
}
