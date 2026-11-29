import { Decimal } from './decimal.js';
import { DomainError, type Clock, type InstrumentSpec, type PriceQuote } from './types.js';

export interface RawQuoteInput {
  instrument: string;
  time: string;
  bid: string;
  ask: string;
  tradeable: boolean;
  status: 'tradeable' | 'non-tradeable' | 'invalid';
  source: PriceQuote['source'];
}

export function normalizeQuote(
  raw: RawQuoteInput,
  instrumentSpec: InstrumentSpec | undefined,
  now: Date,
  maxAgeMs: number,
): PriceQuote {
  const bid = Decimal.parse(raw.bid);
  const ask = Decimal.parse(raw.ask);
  if (bid.lte(Decimal.ZERO) || ask.lte(Decimal.ZERO) || ask.lt(bid)) {
    throw new DomainError(
      'INVALID_PRICE_PRECISION',
      `Invalid bid/ask quote for ${raw.instrument}: bid=${raw.bid}, ask=${raw.ask}`,
      { instrument: raw.instrument, bid: raw.bid, ask: raw.ask },
    );
  }

  const displayPrecision = instrumentSpec?.displayPrecision ?? 5;
  const pipLocation = instrumentSpec?.pipLocation ?? -4;
  const pipSize = Decimal.pow10(pipLocation);

  const mid = bid.add(ask).div(Decimal.fromInt(2), displayPrecision + 1, 'HALF_EVEN');
  const spreadPips = ask.sub(bid).div(pipSize, 1, 'HALF_UP');

  const quoteMs = Date.parse(raw.time);
  const ageMs = Number.isNaN(quoteMs) ? Number.POSITIVE_INFINITY : Math.max(0, now.getTime() - quoteMs);
  const stale = !Number.isFinite(ageMs) || ageMs > maxAgeMs;

  return {
    instrument: raw.instrument,
    time: raw.time,
    bid: bid.toFixed(displayPrecision, 'HALF_EVEN'),
    ask: ask.toFixed(displayPrecision, 'HALF_EVEN'),
    mid: mid.toFixed(displayPrecision + 1, 'HALF_EVEN'),
    spreadPips: spreadPips.toFixed(1, 'HALF_UP'),
    tradeable: raw.tradeable,
    status: raw.status,
    ageMs: Number.isFinite(ageMs) ? ageMs : undefined,
    stale,
    source: raw.source,
  };
}

/**
 * In-memory quote cache with monotonic freshness enforcement against an injectable UTC clock.
 */
export class QuoteCache {
  private readonly store = new Map<string, PriceQuote>();
  private readonly maxAgeMs: number;
  private readonly clock: Clock;

  constructor(maxAgeMs: number, clock: Clock = () => new Date()) {
    this.maxAgeMs = maxAgeMs;
    this.clock = clock;
  }

  put(quote: PriceQuote): void {
    const existing = this.store.get(quote.instrument);
    if (existing) {
      const existingMs = Date.parse(existing.time);
      const incomingMs = Date.parse(quote.time);
      if (!Number.isNaN(existingMs) && !Number.isNaN(incomingMs) && incomingMs < existingMs) {
        return; // ignore out-of-order older ticks
      }
    }
    this.store.set(quote.instrument, quote);
  }

  putMany(quotes: readonly PriceQuote[]): void {
    for (const q of quotes) {
      this.put(q);
    }
  }

  get(instrument: string, allowStale = false): PriceQuote | undefined {
    const cached = this.store.get(instrument);
    if (!cached) {
      return undefined;
    }
    const nowMs = this.clock().getTime();
    const quoteMs = Date.parse(cached.time);
    const ageMs = Number.isNaN(quoteMs) ? Number.POSITIVE_INFINITY : Math.max(0, nowMs - quoteMs);
    const stale = !Number.isFinite(ageMs) || ageMs > this.maxAgeMs;

    if (stale && !allowStale) {
      return undefined;
    }

    return {
      ...cached,
      ageMs: Number.isFinite(ageMs) ? ageMs : undefined,
      stale,
      source: 'cache',
    };
  }

  assertFresh(quote: PriceQuote): void {
    const nowMs = this.clock().getTime();
    const quoteMs = Date.parse(quote.time);
    const ageMs = Number.isNaN(quoteMs) ? Number.POSITIVE_INFINITY : Math.max(0, nowMs - quoteMs);
    if (!Number.isFinite(ageMs) || ageMs > this.maxAgeMs) {
      throw new DomainError(
        'STALE_QUOTE',
        `Quote for ${quote.instrument} is stale (age ${ageMs}ms exceeds limit ${this.maxAgeMs}ms)`,
        {
          instrument: quote.instrument,
          quoteTime: quote.time,
          nowUtc: this.clock().toISOString(),
          ageMs,
          maxAgeMs: this.maxAgeMs,
        },
      );
    }
  }

  clear(): void {
    this.store.clear();
  }
}
