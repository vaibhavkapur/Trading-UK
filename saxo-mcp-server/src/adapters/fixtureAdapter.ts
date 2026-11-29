import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { Decimal } from '../domain/decimal.js';
import {
  CapabilityDeniedError,
  ConfigurationError,
  ReconciliationRequiredError,
} from '../domain/errors.js';
import { validateInstrumentIdentity } from '../domain/identity.js';
import type {
  Account,
  AssetType,
  BrokerOrderRecord,
  BrokerOrderRequest,
  Clock,
  Instrument,
  Quote,
  QuoteUnavailableReason,
  RawPosition,
} from '../domain/types.js';
import { SystemClock } from '../domain/types.js';
import { sanitizeUntrustedText } from '../security/redaction.js';
import type {
  SaxoBrokerPort,
  SearchInstrumentsParams,
  SimCapabilitiesReport,
} from './brokerPort.js';

interface FixtureQuoteRow {
  uic: number;
  assetType: AssetType;
  status: 'AVAILABLE' | 'UNAVAILABLE';
  priceTypeBid?: string;
  priceTypeAsk?: string;
  bid?: string;
  ask?: string;
  mid?: string;
  currency: string;
  delayedByMinutes?: number;
  marketState: string;
  quoteAgeOffsetSeconds?: number;
  unavailableReason?: QuoteUnavailableReason;
  message?: string;
}

export interface AmbiguousFaultBehavior {
  /** If true, the simulated SIM broker persists the order before timing out the response. */
  orderAcceptedBeforeTimeout: boolean;
  /** Number of times to trigger the ambiguous timeout before returning normally. */
  remainingTriggers: number;
}

/**
 * Offline fixture adapter implementing SaxoBrokerPort with zero external network
 * calls or secrets. Supports deterministic quote ages and fault injection for
 * ambiguous-timeout reconciliation tests.
 */
export class FixtureSaxoAdapter implements SaxoBrokerPort {
  public readonly adapterType = 'offline-fixture' as const;

  private readonly instruments: Instrument[];
  private readonly accounts: Account[];
  private readonly positions: RawPosition[];
  private readonly quoteRows: Map<string, FixtureQuoteRow>;
  private readonly orders = new Map<string, BrokerOrderRecord>();
  private readonly clock: Clock;
  private orderCounter = 1000;
  private ambiguousFaultByRef = new Map<string, AmbiguousFaultBehavior>();

  public constructor(options: { fixturesDir: string; clock?: Clock }) {
    this.clock = options.clock ?? new SystemClock();
    this.instruments = loadJson<{ instruments: Instrument[] }>(
      join(options.fixturesDir, 'instruments.json'),
    ).instruments.map((inst) => ({
      ...inst,
      description: sanitizeUntrustedText(inst.description),
    }));

    this.accounts = loadJson<{ accounts: Account[] }>(
      join(options.fixturesDir, 'accounts.json'),
    ).accounts;

    this.positions = loadJson<{ positions: RawPosition[] }>(
      join(options.fixturesDir, 'positions.json'),
    ).positions;

    const rawQuotes = loadJson<{ quotes: FixtureQuoteRow[] }>(
      join(options.fixturesDir, 'quotes.json'),
    ).quotes;
    this.quoteRows = new Map(
      rawQuotes.map((q) => [quoteKey(q.uic, q.assetType), q]),
    );
  }

  /**
   * Test/demo helper: injects an ambiguous network timeout on the next placement for
   * a given externalReference to exercise reconciliation-before-retry logic.
   */
  public injectAmbiguousTimeout(
    externalReference: string,
    orderAcceptedBeforeTimeout: boolean,
  ): void {
    this.ambiguousFaultByRef.set(externalReference, {
      orderAcceptedBeforeTimeout,
      remainingTriggers: 1,
    });
  }

  public async searchInstruments(params: SearchInstrumentsParams): Promise<Instrument[]> {
    const q = params.query?.trim().toLowerCase();
    const limit = Math.min(Math.max(params.limit ?? 25, 1), 100);

    const filtered = this.instruments.filter((inst) => {
      if (params.assetTypes && params.assetTypes.length > 0) {
        if (!params.assetTypes.includes(inst.assetType)) {
          return false;
        }
      }
      if (params.exchangeId) {
        if (inst.exchangeId.toLowerCase() !== params.exchangeId.toLowerCase()) {
          return false;
        }
      }
      if (q) {
        const hay = `${inst.symbol} ${inst.description} ${inst.assetType} ${inst.exchangeId} ${inst.uic}`.toLowerCase();
        if (!hay.includes(q)) {
          return false;
        }
      }
      return true;
    });

    return filtered.slice(0, limit);
  }

  public async getInstrumentByIdentity(
    uic: number,
    assetType: AssetType,
  ): Promise<Instrument> {
    return validateInstrumentIdentity(this.instruments, uic, assetType);
  }

  public async listAccounts(): Promise<Account[]> {
    return this.accounts.map((a) => ({ ...a }));
  }

  public async getAccount(accountKey: string): Promise<Account> {
    const account = this.accounts.find((a) => a.accountKey === accountKey);
    if (!account) {
      throw new CapabilityDeniedError(
        'ACCOUNT_NOT_FOUND',
        `SIM account "${accountKey}" was not found in fixtures.`,
        { details: { accountKey } },
      );
    }
    return { ...account };
  }

  public async getPositions(accountKey?: string): Promise<RawPosition[]> {
    if (!accountKey) {
      return this.positions.map((p) => ({ ...p }));
    }
    // Validate account exists
    await this.getAccount(accountKey);
    return this.positions
      .filter((p) => p.accountKey === accountKey)
      .map((p) => ({ ...p }));
  }

  public async getQuote(
    uic: number,
    assetType: AssetType,
    maxQuoteAgeSeconds: number,
  ): Promise<Quote> {
    // Strictly validate UIC + AssetType first — wrong AssetType is always rejected
    const instrument = validateInstrumentIdentity(this.instruments, uic, assetType);
    const now = this.clock.now();
    const row = this.quoteRows.get(quoteKey(uic, assetType));

    if (!row || row.status === 'UNAVAILABLE' || !row.bid || !row.ask || !row.mid) {
      return {
        uic: instrument.uic,
        assetType: instrument.assetType,
        symbol: instrument.symbol,
        status: 'UNAVAILABLE',
        unavailableReason: row?.unavailableReason ?? 'NO_SIM_FEED',
        message:
          row?.message ??
          `No SIM market data feed is available for ${instrument.symbol} (${instrument.uic}/${instrument.assetType}).`,
        currency: instrument.currency,
        marketState: row?.marketState ?? 'Unavailable',
        checkedAtUtc: now.toISOString(),
      };
    }

    const ageSeconds = Math.max(0, row.quoteAgeOffsetSeconds ?? 0);
    const quoteTs = new Date(now.getTime() - ageSeconds * 1000);
    const bidDec = Decimal.parse(row.bid);
    const askDec = Decimal.parse(row.ask);
    const spread = askDec.sub(bidDec).toFixed(instrument.pricePrecision);

    return {
      uic: instrument.uic,
      assetType: instrument.assetType,
      symbol: instrument.symbol,
      status: 'AVAILABLE',
      priceTypeBid: row.priceTypeBid ?? 'Indicative',
      priceTypeAsk: row.priceTypeAsk ?? 'Indicative',
      bid: bidDec.toFixed(instrument.pricePrecision),
      ask: askDec.toFixed(instrument.pricePrecision),
      mid: Decimal.parse(row.mid).toFixed(instrument.pricePrecision),
      spread,
      currency: row.currency,
      delayedByMinutes: row.delayedByMinutes ?? 0,
      marketState: row.marketState,
      quoteTimestampUtc: quoteTs.toISOString(),
      quoteAgeSeconds: ageSeconds,
      isStale: ageSeconds > maxQuoteAgeSeconds,
      maxQuoteAgeSeconds,
    };
  }

  public async placeDemoOrder(request: BrokerOrderRequest): Promise<BrokerOrderRecord> {
    // Validate identity and account
    await this.getAccount(request.accountKey);
    await this.getInstrumentByIdentity(request.uic, request.assetType);

    const fault = this.ambiguousFaultByRef.get(request.externalReference);
    if (fault && fault.remainingTriggers > 0) {
      fault.remainingTriggers -= 1;
      if (fault.orderAcceptedBeforeTimeout) {
        // Broker accepted order internally, then gateway timed out before replying
        const accepted = this.createOrderRecord(request);
        this.orders.set(request.externalReference, accepted);
      }
      throw new ReconciliationRequiredError(
        'AMBIGUOUS_BROKER_RESPONSE',
        `Simulated gateway timeout while submitting SIM demo order for externalReference "${request.externalReference}". Reconciliation is required before any retry.`,
        {
          retryable: false,
          details: { externalReference: request.externalReference },
        },
      );
    }

    const existing = this.orders.get(request.externalReference);
    if (existing) {
      return { ...existing };
    }

    const record = this.createOrderRecord(request);
    this.orders.set(request.externalReference, record);
    return { ...record };
  }

  public async findOrderByExternalReference(
    accountKey: string,
    externalReference: string,
  ): Promise<BrokerOrderRecord | null> {
    const order = this.orders.get(externalReference);
    if (!order || order.accountKey !== accountKey) {
      return null;
    }
    return { ...order };
  }

  public getSimCapabilities(): SimCapabilitiesReport {
    return {
      adapter: 'offline-fixture',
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
        'Running in offline-fixture mode: zero external network requests or brokerage credentials required.',
        'Missing or unentitled market data (e.g. UK Gilts or unentitled LSE tickers) is explicitly returned as UNAVAILABLE.',
        'Historical performance and tax reporting endpoints are marked unavailable in SIM.',
      ],
    };
  }

  private createOrderRecord(request: BrokerOrderRequest): BrokerOrderRecord {
    this.orderCounter += 1;
    return {
      orderId: `SIM-ORD-${this.orderCounter}`,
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
}

function quoteKey(uic: number, assetType: AssetType): string {
  return `${uic}:${assetType}`;
}

function loadJson<T>(filePath: string): T {
  try {
    return JSON.parse(readFileSync(filePath, 'utf-8')) as T;
  } catch (err) {
    throw new ConfigurationError(
      'FIXTURE_LOAD_ERROR',
      `Failed to load fixture "${filePath}": ${err instanceof Error ? err.message : String(err)}`,
    );
  }
}
