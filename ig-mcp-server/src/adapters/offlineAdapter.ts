import fs from 'node:fs';
import path from 'node:path';
import type { AppConfig } from '../config/loader.js';
import type { Clock } from '../domain/clock.js';
import { Decimal } from '../domain/decimal.js';
import type {
  AccountSummary,
  BrokerDealSubmission,
  ClientSentimentResult,
  DealConfirmation,
  DealingRules,
  InstrumentType,
  MarketDetails,
  MarketStatus,
  MarketSummary,
  PositionMetrics,
  PositionRecord,
  PositionsSnapshot,
  ProductType,
} from '../domain/types.js';
import { sanitizeUntrustedText } from '../security/sanitize.js';
import {
  annotateQuoteFreshness,
  computeMidAndSpread,
  type BrokerDealRequest,
  type IgBrokerAdapter,
} from './broker.js';
import type { QuoteSnapshotCache } from './snapshotCache.js';

interface FixtureMarket {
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
  high: string | null;
  low: string | null;
  netChange: string | null;
  percentageChange: string | null;
  scalingFactor: string;
  lotSize: string;
  contractSize: string;
  valueOfOnePip: string;
  marginFactor: string;
  dealingRules: DealingRules;
  quoteAgeMs: number;
  fixedUpdateTimeUtc?: string;
  streamingPricesAvailable: boolean;
  tradingHoursNote: string;
}

interface MarketsFixtureFile {
  datasetVersion: string;
  markets: FixtureMarket[];
}

interface PositionsFixtureFile {
  account: AccountSummary;
  positions: PositionRecord[];
}

interface SentimentFixtureEntry {
  marketId: string;
  longPositionPercentage: number;
  shortPositionPercentage: number;
  relatedMarketIds: string[];
}

interface SentimentFixtureFile {
  sentiments: SentimentFixtureEntry[];
}

export type SimulatedOutcomeMode =
  | 'ACCEPT'
  | 'REJECT_BROKER_LEVEL'
  | 'REJECT_INSUFFICIENT_FUNDS'
  | 'AMBIGUOUS_TIMEOUT_THEN_ACCEPT'
  | 'AMBIGUOUS_TIMEOUT_THEN_REJECT';

export interface OfflineAdapterOptions {
  fixturesDir: string;
  config: AppConfig;
  clock: Clock;
  snapshotCache?: QuoteSnapshotCache;
}

export function computePositionMetrics(pos: PositionRecord): PositionMetrics {
  const size = Decimal.parse(pos.size);
  const openLevel = Decimal.parse(pos.openLevel);
  const currentLevel = Decimal.parse(pos.currentLevel);
  const contractSize = Decimal.parse(pos.contractSize);
  const valueOfOnePip = Decimal.parse(pos.valueOfOnePip);
  const marginFactor = Decimal.parse(pos.marginFactor);

  const notional = size.mul(contractSize).mul(currentLevel);
  const requiredMargin = notional.mul(marginFactor);

  const priceDiff =
    pos.direction === 'BUY' ? currentLevel.sub(openLevel) : openLevel.sub(currentLevel);
  const unrealizedPnl = priceDiff.mul(size).mul(valueOfOnePip);

  let maxLossToStopGbp: string | null = null;
  if (pos.stopLevel !== null) {
    const stopLevel = Decimal.parse(pos.stopLevel);
    const stopDist =
      pos.direction === 'BUY' ? openLevel.sub(stopLevel).abs() : stopLevel.sub(openLevel).abs();
    maxLossToStopGbp = stopDist.mul(size).mul(valueOfOnePip).toFixed(2);
  }

  return {
    ...pos,
    instrumentName: sanitizeUntrustedText(pos.instrumentName),
    notionalExposureGbp: notional.toFixed(2),
    requiredMarginGbp: requiredMargin.toFixed(2),
    unrealizedPnlGbp: unrealizedPnl.toFixed(2),
    maxLossToStopGbp,
  };
}

export function buildPositionsSnapshot(
  account: AccountSummary,
  positions: PositionRecord[],
  asOfUtc: string,
): PositionsSnapshot {
  const enriched = positions.map(computePositionMetrics);

  let grossExposure = Decimal.ZERO;
  let netExposure = Decimal.ZERO;
  let totalMargin = Decimal.ZERO;
  let totalUnrealizedPnl = Decimal.ZERO;
  let totalDefinedStopRisk = Decimal.ZERO;

  for (const pos of enriched) {
    const notional = Decimal.parse(pos.notionalExposureGbp);
    grossExposure = grossExposure.add(notional);
    netExposure = pos.direction === 'BUY' ? netExposure.add(notional) : netExposure.sub(notional);
    totalMargin = totalMargin.add(Decimal.parse(pos.requiredMarginGbp));
    totalUnrealizedPnl = totalUnrealizedPnl.add(Decimal.parse(pos.unrealizedPnlGbp));
    if (pos.maxLossToStopGbp !== null) {
      totalDefinedStopRisk = totalDefinedStopRisk.add(Decimal.parse(pos.maxLossToStopGbp));
    }
  }

  const balance = Decimal.parse(account.balance);
  const equity = balance.add(totalUnrealizedPnl);
  const available = equity.sub(totalMargin);
  const marginUtilizationPct = equity.isPositive()
    ? totalMargin.div(equity).mul(Decimal.parse('100')).toFixed(2)
    : '100.00';

  const refreshedAccount: AccountSummary = {
    ...account,
    deposit: totalMargin.toFixed(2),
    profitLoss: totalUnrealizedPnl.toFixed(2),
    available: available.toFixed(2),
  };

  return {
    account: refreshedAccount,
    positions: enriched,
    aggregate: {
      positionCount: enriched.length,
      grossExposureGbp: grossExposure.toFixed(2),
      netExposureGbp: netExposure.toFixed(2),
      totalMarginUsedGbp: totalMargin.toFixed(2),
      marginUtilizationPct,
      totalUnrealizedPnlGbp: totalUnrealizedPnl.toFixed(2),
      totalDefinedStopRiskGbp: totalDefinedStopRisk.toFixed(2),
    },
    asOfUtc,
  };
}

/**
 * Deterministic offline IG demo adapter backed by local JSON fixtures.
 * Supports full read-only workflows, controlled demo order simulation,
 * deal-reference confirmation before state updates, and injectable failure modes
 * (rejected confirmations, ambiguous timeouts, stale quotes, closed markets).
 */
export class OfflineIgBrokerAdapter implements IgBrokerAdapter {
  public readonly adapterName = 'offline-fixture-adapter';
  public readonly environment = 'OFFLINE_DEMO' as const;

  private readonly config: AppConfig;
  private readonly clock: Clock;
  private readonly snapshotCache?: QuoteSnapshotCache;
  private readonly markets = new Map<string, FixtureMarket>();
  private readonly sentiments = new Map<string, SentimentFixtureEntry>();
  private account: AccountSummary;
  private positions: PositionRecord[];
  private readonly confirmations = new Map<string, DealConfirmation>();
  private readonly pendingPositionOnConfirm = new Map<string, PositionRecord>();
  private nextOutcomeMode: SimulatedOutcomeMode = 'ACCEPT';
  private dealCounter = 100;

  public constructor(options: OfflineAdapterOptions) {
    this.config = options.config;
    this.clock = options.clock;
    this.snapshotCache = options.snapshotCache;

    const marketsPath = path.resolve(options.fixturesDir, 'markets.json');
    const positionsPath = path.resolve(options.fixturesDir, 'positions.json');
    const sentimentPath = path.resolve(options.fixturesDir, 'sentiment.json');

    const marketsFile = JSON.parse(fs.readFileSync(marketsPath, 'utf8')) as MarketsFixtureFile;
    for (const m of marketsFile.markets) {
      this.markets.set(m.epic, { ...m });
    }

    const positionsFile = JSON.parse(fs.readFileSync(positionsPath, 'utf8')) as PositionsFixtureFile;
    this.account = { ...positionsFile.account };
    this.positions = positionsFile.positions.map((p) => ({ ...p }));

    const sentimentFile = JSON.parse(fs.readFileSync(sentimentPath, 'utf8')) as SentimentFixtureFile;
    for (const s of sentimentFile.sentiments) {
      this.sentiments.set(s.marketId.toUpperCase(), { ...s });
    }
  }

  /**
   * Test/demo helper: configure how the next demo deal submission behaves.
   */
  public setNextSimulatedOutcome(mode: SimulatedOutcomeMode): void {
    this.nextOutcomeMode = mode;
  }

  /**
   * Test/demo helper: inject or override a market fixture (e.g. adversarial name or status change).
   */
  public upsertFixtureMarket(market: FixtureMarket): void {
    this.markets.set(market.epic, { ...market });
  }

  /**
   * Test/demo helper: update quote age or market status for an existing fixture.
   */
  public patchMarket(
    epic: string,
    patch: Partial<Pick<FixtureMarket, 'marketStatus' | 'quoteAgeMs' | 'bid' | 'offer' | 'instrumentName'>>,
  ): void {
    const existing = this.markets.get(epic);
    if (!existing) {
      throw new Error(`Fixture market not found: ${epic}`);
    }
    this.markets.set(epic, { ...existing, ...patch });
  }

  private resolveMarketDetails(fixture: FixtureMarket): MarketDetails {
    const nowMs = this.clock.nowMs();
    const cached = this.snapshotCache?.get(fixture.epic) ?? null;

    const bid = cached ? cached.bid : fixture.bid;
    const offer = cached ? cached.offer : fixture.offer;
    const marketStatus = cached ? cached.marketStatus : fixture.marketStatus;
    const quoteTimestampUtc = cached
      ? cached.marketUpdateTimeUtc
      : fixture.fixedUpdateTimeUtc ?? new Date(nowMs - fixture.quoteAgeMs).toISOString();
    const source = cached ? 'STREAM_CACHE' : 'OFFLINE_FIXTURE';

    const freshness = annotateQuoteFreshness(
      quoteTimestampUtc,
      nowMs,
      this.config.quoteFreshness,
      source,
    );
    const { mid, spread } = computeMidAndSpread(bid, offer);

    return {
      epic: fixture.epic,
      marketId: fixture.marketId,
      instrumentName: sanitizeUntrustedText(fixture.instrumentName),
      instrumentType: fixture.instrumentType,
      productType: fixture.productType,
      expiry: fixture.expiry,
      currencyCode: fixture.currencyCode,
      marketStatus,
      bid,
      offer,
      mid,
      spread,
      high: fixture.high,
      low: fixture.low,
      netChange: fixture.netChange,
      percentageChange: fixture.percentageChange,
      updateTimeUtc: quoteTimestampUtc,
      freshness,
      streamingPricesAvailable: fixture.streamingPricesAvailable,
      scalingFactor: fixture.scalingFactor,
      lotSize: fixture.lotSize,
      contractSize: fixture.contractSize,
      valueOfOnePip: fixture.valueOfOnePip,
      marginFactor: fixture.marginFactor,
      dealingRules: { ...fixture.dealingRules },
      tradingHoursNote: sanitizeUntrustedText(fixture.tradingHoursNote),
    };
  }

  public async searchMarkets(searchTerm: string, limit = 20): Promise<MarketSummary[]> {
    const query = searchTerm.trim().toLowerCase();
    const results: MarketSummary[] = [];

    for (const fixture of this.markets.values()) {
      const haystack = `${fixture.epic} ${fixture.marketId} ${fixture.instrumentName} ${fixture.instrumentType} ${fixture.productType}`.toLowerCase();
      if (!query || haystack.includes(query)) {
        const details = this.resolveMarketDetails(fixture);
        const {
          high: _h,
          low: _l,
          scalingFactor: _sf,
          lotSize: _ls,
          contractSize: _cs,
          valueOfOnePip: _vop,
          marginFactor: _mf,
          dealingRules: _dr,
          tradingHoursNote: _thn,
          ...summary
        } = details;
        results.push(summary);
      }
      if (results.length >= limit) {
        break;
      }
    }

    return results;
  }

  public async getMarket(epic: string): Promise<MarketDetails | null> {
    const fixture = this.markets.get(epic);
    if (!fixture) {
      return null;
    }
    return this.resolveMarketDetails(fixture);
  }

  public async getPositions(): Promise<PositionsSnapshot> {
    // Sync current levels from latest fixture/cache prices
    const updatedPositions = this.positions.map((pos) => {
      const fixture = this.markets.get(pos.epic);
      if (!fixture) {
        return pos;
      }
      const details = this.resolveMarketDetails(fixture);
      const mark = pos.direction === 'BUY' ? details.bid ?? pos.currentLevel : details.offer ?? pos.currentLevel;
      return { ...pos, currentLevel: mark };
    });

    return buildPositionsSnapshot(this.account, updatedPositions, this.clock.nowIso());
  }

  public async getSentiment(marketId: string): Promise<ClientSentimentResult> {
    const key = marketId.trim().toUpperCase();
    const entry = this.sentiments.get(key);
    const retrievedAtUtc = this.clock.nowIso();
    if (!entry) {
      return {
        marketId,
        available: false,
        longPositionPercentage: null,
        shortPositionPercentage: null,
        relatedMarketIds: [],
        reason: 'Client sentiment is unavailable for this marketId in the current feed.',
        retrievedAtUtc,
      };
    }

    return {
      marketId: entry.marketId,
      available: true,
      longPositionPercentage: entry.longPositionPercentage,
      shortPositionPercentage: entry.shortPositionPercentage,
      relatedMarketIds: [...entry.relatedMarketIds],
      retrievedAtUtc,
    };
  }

  public async submitDemoPosition(request: BrokerDealRequest): Promise<BrokerDealSubmission> {
    const mode = this.nextOutcomeMode;
    this.nextOutcomeMode = 'ACCEPT'; // Reset to default after single shot

    const fixture = this.markets.get(request.epic);
    const nowIso = this.clock.nowIso();

    if (!fixture) {
      this.confirmations.set(request.dealReference, {
        dealReference: request.dealReference,
        dealId: null,
        epic: request.epic,
        dealStatus: 'REJECTED',
        status: 'REJECTED',
        reason: 'MARKET_NOT_FOUND',
        direction: request.direction,
        size: request.size,
        level: null,
        stopLevel: null,
        limitLevel: null,
        confirmedAtUtc: nowIso,
      });
      return {
        dealReference: request.dealReference,
        submittedAtUtc: nowIso,
        transportStatus: 'SUBMITTED',
      };
    }

    const details = this.resolveMarketDetails(fixture);
    const fillLevel = request.direction === 'BUY' ? details.offer : details.bid;

    if (mode === 'REJECT_BROKER_LEVEL' || mode === 'REJECT_INSUFFICIENT_FUNDS' || !fillLevel) {
      const reason =
        mode === 'REJECT_INSUFFICIENT_FUNDS'
          ? 'INSUFFICIENT_FUNDS'
          : !fillLevel
            ? 'MARKET_UNAVAILABLE'
            : 'ATTACHED_ORDER_LEVEL_ERROR';
      this.confirmations.set(request.dealReference, {
        dealReference: request.dealReference,
        dealId: null,
        epic: request.epic,
        dealStatus: 'REJECTED',
        status: 'REJECTED',
        reason,
        direction: request.direction,
        size: request.size,
        level: null,
        stopLevel: null,
        limitLevel: null,
        confirmedAtUtc: nowIso,
      });
      return {
        dealReference: request.dealReference,
        submittedAtUtc: nowIso,
        transportStatus: 'SUBMITTED',
      };
    }

    const fillDec = Decimal.parse(fillLevel);
    const stopDistDec = Decimal.parse(request.stopDistance);
    const stopLevel =
      request.direction === 'BUY' ? fillDec.sub(stopDistDec) : fillDec.add(stopDistDec);
    const limitLevel = request.limitDistance
      ? request.direction === 'BUY'
        ? fillDec.add(Decimal.parse(request.limitDistance))
        : fillDec.sub(Decimal.parse(request.limitDistance))
      : null;

    if (mode === 'AMBIGUOUS_TIMEOUT_THEN_REJECT') {
      this.confirmations.set(request.dealReference, {
        dealReference: request.dealReference,
        dealId: null,
        epic: request.epic,
        dealStatus: 'REJECTED',
        status: 'REJECTED',
        reason: 'ORDER_TIMED_OUT_UPSTREAM',
        direction: request.direction,
        size: request.size,
        level: null,
        stopLevel: null,
        limitLevel: null,
        confirmedAtUtc: nowIso,
      });
      return {
        dealReference: request.dealReference,
        submittedAtUtc: nowIso,
        transportStatus: 'AMBIGUOUS_TIMEOUT',
      };
    }

    this.dealCounter += 1;
    const dealId = `DIAAAA-DEMO-${String(this.dealCounter).padStart(4, '0')}`;
    const pendingPos: PositionRecord = {
      dealId,
      dealReference: request.dealReference,
      epic: request.epic,
      instrumentName: details.instrumentName,
      productType: details.productType,
      direction: request.direction,
      size: request.size,
      openLevel: fillLevel,
      currentLevel: fillLevel,
      stopLevel: stopLevel.toString(),
      limitLevel: limitLevel ? limitLevel.toString() : null,
      currency: details.currencyCode,
      contractSize: details.contractSize,
      valueOfOnePip: details.valueOfOnePip,
      marginFactor: details.marginFactor,
      controlledRisk: request.guaranteedStop,
      createdDateUtc: nowIso,
    };

    // IMPORTANT: Do NOT add to this.positions yet! Position state only updates
    // once getDealConfirmation confirms ACCEPTED (reconciliation-first semantics).
    this.pendingPositionOnConfirm.set(request.dealReference, pendingPos);
    this.confirmations.set(request.dealReference, {
      dealReference: request.dealReference,
      dealId,
      epic: request.epic,
      dealStatus: 'ACCEPTED',
      status: 'OPEN',
      reason: 'SUCCESS',
      direction: request.direction,
      size: request.size,
      level: fillLevel,
      stopLevel: stopLevel.toString(),
      limitLevel: limitLevel ? limitLevel.toString() : null,
      confirmedAtUtc: nowIso,
    });

    return {
      dealReference: request.dealReference,
      submittedAtUtc: nowIso,
      transportStatus:
        mode === 'AMBIGUOUS_TIMEOUT_THEN_ACCEPT' ? 'AMBIGUOUS_TIMEOUT' : 'SUBMITTED',
    };
  }

  public async getDealConfirmation(dealReference: string): Promise<DealConfirmation> {
    const conf = this.confirmations.get(dealReference);
    if (!conf) {
      return {
        dealReference,
        dealId: null,
        epic: null,
        dealStatus: 'UNKNOWN',
        status: 'UNKNOWN',
        reason: 'DEAL_REFERENCE_NOT_FOUND',
        direction: null,
        size: null,
        level: null,
        stopLevel: null,
        limitLevel: null,
        confirmedAtUtc: this.clock.nowIso(),
      };
    }

    // Commit position only upon confirmed ACCEPTED status, idempotently.
    if (conf.dealStatus === 'ACCEPTED') {
      const pending = this.pendingPositionOnConfirm.get(dealReference);
      if (pending) {
        this.pendingPositionOnConfirm.delete(dealReference);
        if (!this.positions.some((p) => p.dealReference === dealReference)) {
          this.positions.push(pending);
        }
      }
    }

    return { ...conf };
  }
}
