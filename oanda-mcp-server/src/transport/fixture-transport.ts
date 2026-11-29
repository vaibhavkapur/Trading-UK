import { readFileSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { Decimal } from '../domain/decimal.js';
import { normalizeQuote, type RawQuoteInput } from '../domain/quote-cache.js';
import {
  DomainError,
  type AccountSnapshot,
  type Clock,
  type InstrumentSpec,
  type PriceQuote,
  type TransactionRecord,
} from '../domain/types.js';
import type {
  BrokerTransport,
  PracticeOrderRequest,
  PracticeOrderResponse,
  RawTransactionDelta,
} from './types.js';

interface InstrumentsFixtureFile {
  instruments: InstrumentSpec[];
}

interface PricesFixtureFile {
  asOf: string;
  prices: Array<Omit<RawQuoteInput, 'source'>>;
}

interface TransactionsFixtureFile {
  accountId: string;
  lastTransactionID: string;
  transactions: TransactionRecord[];
}

interface AmbiguousSubmitFault {
  commitOrderBehindTheScenes: boolean;
  errorMessage: string;
}

interface TransactionGapFault {
  deltaTransactions: TransactionRecord[];
  fullSnapshotTransactions: TransactionRecord[];
}

/**
 * Deterministic offline broker transport backed by synthetic JSON fixtures.
 * Supports fault injection for stream gaps, ambiguous submission timeouts, market closures,
 * and adversarial untrusted text testing.
 */
export class FixtureTransport implements BrokerTransport {
  readonly mode = 'fixture' as const;

  private instruments: InstrumentSpec[];
  private rawQuotes: Map<string, Omit<RawQuoteInput, 'source'>>;
  private account: AccountSnapshot;
  private transactions: TransactionRecord[];
  private readonly quoteMaxAgeMs: number;
  private readonly clock: Clock;

  private submitCallCount = 0;
  private pendingGapFault: TransactionGapFault | undefined;
  private pendingAmbiguousSubmit: AmbiguousSubmitFault | undefined;

  constructor(options: {
    fixtureDir: string;
    quoteMaxAgeMs: number;
    clock?: Clock;
  }) {
    const dir = resolve(options.fixtureDir);
    this.quoteMaxAgeMs = options.quoteMaxAgeMs;
    this.clock = options.clock ?? (() => new Date());

    const instrumentsFile = JSON.parse(
      readFileSync(join(dir, 'instruments.json'), 'utf8'),
    ) as InstrumentsFixtureFile;
    const pricesFile = JSON.parse(
      readFileSync(join(dir, 'prices.json'), 'utf8'),
    ) as PricesFixtureFile;
    const accountFile = JSON.parse(
      readFileSync(join(dir, 'account.json'), 'utf8'),
    ) as AccountSnapshot;
    const transactionsFile = JSON.parse(
      readFileSync(join(dir, 'transactions.json'), 'utf8'),
    ) as TransactionsFixtureFile;

    this.instruments = structuredClone(instrumentsFile.instruments);
    this.rawQuotes = new Map(pricesFile.prices.map((p) => [p.instrument, structuredClone(p)]));
    this.account = structuredClone(accountFile);
    this.transactions = structuredClone(transactionsFile.transactions);
  }

  getSubmitCallCount(): number {
    return this.submitCallCount;
  }

  overrideQuotes(quotes: ReadonlyArray<Omit<RawQuoteInput, 'source'>>): void {
    for (const q of quotes) {
      this.rawQuotes.set(q.instrument, structuredClone(q));
    }
  }

  injectUntrustedText(payload: {
    instrumentName?: string;
    instrumentDisplayName?: string;
    transactionComment?: string;
    accountAlias?: string;
  }): void {
    if (payload.accountAlias !== undefined) {
      this.account.alias = payload.accountAlias;
    }
    if (payload.instrumentName && payload.instrumentDisplayName !== undefined) {
      const target = this.instruments.find((i) => i.name === payload.instrumentName);
      if (target) {
        target.displayName = payload.instrumentDisplayName;
      }
    }
    if (payload.transactionComment !== undefined && this.transactions.length > 0) {
      this.transactions[this.transactions.length - 1]!.comment = payload.transactionComment;
    }
  }

  injectTransactionGap(
    deltaTransactions: readonly TransactionRecord[],
    fullSnapshotTransactions: readonly TransactionRecord[],
  ): void {
    this.pendingGapFault = {
      deltaTransactions: structuredClone([...deltaTransactions]),
      fullSnapshotTransactions: structuredClone([...fullSnapshotTransactions]),
    };
  }

  injectAmbiguousSubmit(options: {
    commitOrderBehindTheScenes: boolean;
    errorMessage?: string;
  }): void {
    this.pendingAmbiguousSubmit = {
      commitOrderBehindTheScenes: options.commitOrderBehindTheScenes,
      errorMessage:
        options.errorMessage ?? 'Simulated upstream HTTP 504 timeout after practice order dispatch',
    };
  }

  async listInstruments(): Promise<InstrumentSpec[]> {
    return structuredClone(this.instruments);
  }

  async getPrices(instruments?: readonly string[]): Promise<PriceQuote[]> {
    const now = this.clock();
    const specMap = new Map(this.instruments.map((i) => [i.name, i]));
    const requested =
      instruments && instruments.length > 0
        ? instruments
        : [...this.rawQuotes.keys()];

    const results: PriceQuote[] = [];
    for (const name of requested) {
      const raw = this.rawQuotes.get(name);
      if (!raw) {
        throw new DomainError('INSTRUMENT_NOT_FOUND', `No fixture quote for instrument "${name}"`, {
          instrument: name,
        });
      }
      results.push(
        normalizeQuote(
          { ...raw, source: 'fixture' },
          specMap.get(name),
          now,
          this.quoteMaxAgeMs,
        ),
      );
    }
    return results;
  }

  async getAccountSnapshot(): Promise<AccountSnapshot> {
    return structuredClone({
      ...this.account,
      asOf: this.clock().toISOString(),
    });
  }

  async getTransactionsSince(sinceTransactionID: string): Promise<RawTransactionDelta> {
    if (this.pendingGapFault) {
      const fault = this.pendingGapFault;
      this.pendingGapFault = undefined;

      // Commit the true full snapshot transactions into ledger so subsequent snapshot refresh recovers them
      for (const tx of fault.fullSnapshotTransactions) {
        if (!this.transactions.some((existing) => existing.id === tx.id)) {
          this.transactions.push(structuredClone(tx));
        }
      }
      const lastFull = fault.fullSnapshotTransactions[fault.fullSnapshotTransactions.length - 1];
      if (lastFull) {
        this.account.lastTransactionID = lastFull.id;
        this.account.balance = lastFull.accountBalance;
      }

      const lastDelta = fault.deltaTransactions[fault.deltaTransactions.length - 1];
      return {
        accountId: this.account.accountId,
        sinceTransactionID,
        lastTransactionID: lastDelta?.id ?? this.account.lastTransactionID,
        transactions: structuredClone(fault.deltaTransactions),
      };
    }

    const since = BigInt(sinceTransactionID);
    const filtered = this.transactions.filter((tx) => BigInt(tx.id) > since);
    return {
      accountId: this.account.accountId,
      sinceTransactionID,
      lastTransactionID: this.account.lastTransactionID,
      transactions: structuredClone(filtered),
    };
  }

  async getAllTransactions(): Promise<TransactionRecord[]> {
    return structuredClone(this.transactions);
  }

  private commitOrder(request: PracticeOrderRequest): PracticeOrderResponse {
    const spec = this.instruments.find((i) => i.name === request.instrument);
    const rawQuote = this.rawQuotes.get(request.instrument);
    if (!spec || !rawQuote) {
      throw new DomainError(
        'INSTRUMENT_NOT_FOUND',
        `Unknown instrument "${request.instrument}" in fixture transport`,
      );
    }

    const units = Decimal.parse(request.units);
    const fillPrice =
      request.orderType === 'LIMIT' && request.limitPrice
        ? request.limitPrice
        : units.isPositive()
          ? rawQuote.ask
          : rawQuote.bid;

    const nextId = (BigInt(this.account.lastTransactionID) + 1n).toString();
    const nowIso = this.clock().toISOString();

    // Update or append position
    const existingPos = this.account.positions.find((p) => p.instrument === request.instrument);
    if (existingPos) {
      const prevUnits = Decimal.parse(existingPos.units);
      const newUnits = prevUnits.add(units);
      if (newUnits.isZero()) {
        this.account.positions = this.account.positions.filter(
          (p) => p.instrument !== request.instrument,
        );
      } else {
        // Weighted average if adding to same direction, otherwise keep avg price
        const sameDirection =
          (prevUnits.isPositive() && units.isPositive()) ||
          (prevUnits.isNegative() && units.isNegative());
        if (sameDirection) {
          const prevNotional = prevUnits.abs().mul(Decimal.parse(existingPos.averagePrice));
          const addNotional = units.abs().mul(Decimal.parse(fillPrice));
          const newAvg = prevNotional
            .add(addNotional)
            .div(newUnits.abs(), spec.displayPrecision, 'HALF_EVEN');
          existingPos.averagePrice = newAvg.toFixed(spec.displayPrecision, 'HALF_EVEN');
        }
        existingPos.units = newUnits.toFixed(spec.tradeUnitsPrecision, 'TRUNC');
      }
    } else {
      this.account.positions.push({
        instrument: request.instrument,
        units: units.toFixed(spec.tradeUnitsPrecision, 'TRUNC'),
        averagePrice: Decimal.parse(fillPrice).toFixed(spec.displayPrecision, 'HALF_EVEN'),
        openedAt: nowIso,
        tradeId: nextId,
      });
    }

    this.account.lastTransactionID = nextId;
    this.account.asOf = nowIso;

    this.transactions.push({
      id: nextId,
      time: nowIso,
      type: 'ORDER_FILL',
      instrument: request.instrument,
      units: units.toFixed(spec.tradeUnitsPrecision, 'TRUNC'),
      price: Decimal.parse(fillPrice).toFixed(spec.displayPrecision, 'HALF_EVEN'),
      pl: '0.00',
      accountBalance: this.account.balance,
      reason: request.orderType === 'LIMIT' ? 'LIMIT_ORDER' : 'MARKET_ORDER',
      clientOrderId: request.clientOrderId,
      comment: `Practice order filled (${request.correlationId})`,
    });

    return {
      transactionId: nextId,
      fillPrice: Decimal.parse(fillPrice).toFixed(spec.displayPrecision, 'HALF_EVEN'),
      units: units.toFixed(spec.tradeUnitsPrecision, 'TRUNC'),
      time: nowIso,
    };
  }

  async submitPracticeOrder(request: PracticeOrderRequest): Promise<PracticeOrderResponse> {
    if (request.intent !== 'PRACTICE_DEMO') {
      throw new DomainError(
        'INVALID_INTENT',
        'FixtureTransport accepts only PRACTICE_DEMO order intents',
      );
    }

    this.submitCallCount += 1;

    if (this.pendingAmbiguousSubmit) {
      const fault = this.pendingAmbiguousSubmit;
      this.pendingAmbiguousSubmit = undefined;
      if (fault.commitOrderBehindTheScenes) {
        this.commitOrder(request);
      }
      throw new DomainError('TRANSPORT_ERROR', fault.errorMessage, {
        clientOrderId: request.clientOrderId,
      });
    }

    return this.commitOrder(request);
  }
}
