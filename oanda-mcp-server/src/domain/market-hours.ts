import type { PriceQuote } from './types.js';

export interface MarketStatusEvaluation {
  marketOpen: boolean;
  session: 'LONDON_NEW_YORK_OVERLAP' | 'LONDON' | 'NEW_YORK' | 'ASIA_PACIFIC' | 'WEEKEND_CLOSED' | 'BROKER_HALTED';
  utcTimestamp: string;
  reason: string;
}

/**
 * Evaluates standard retail FX market hours in UTC:
 * Closed from Friday 22:00:00 UTC through Sunday 21:59:59 UTC.
 * Also honours broker-level quote tradeable=false / non-tradeable status.
 */
export function evaluateFxMarketStatus(now: Date, quote?: PriceQuote): MarketStatusEvaluation {
  const utcDay = now.getUTCDay(); // 0 = Sun, 5 = Fri, 6 = Sat
  const utcHour = now.getUTCHours();
  const utcTimestamp = now.toISOString();

  const isWeekendClosed =
    utcDay === 6 ||
    (utcDay === 5 && utcHour >= 22) ||
    (utcDay === 0 && utcHour < 22);

  if (isWeekendClosed) {
    return {
      marketOpen: false,
      session: 'WEEKEND_CLOSED',
      utcTimestamp,
      reason: 'FX market is closed for the weekend (Friday 22:00 UTC to Sunday 22:00 UTC)',
    };
  }

  if (quote && (!quote.tradeable || quote.status !== 'tradeable')) {
    return {
      marketOpen: false,
      session: 'BROKER_HALTED',
      utcTimestamp,
      reason: `Instrument ${quote.instrument} is marked ${quote.status} (tradeable=${quote.tradeable})`,
    };
  }

  let session: MarketStatusEvaluation['session'];
  if (utcHour >= 13 && utcHour < 17) {
    session = 'LONDON_NEW_YORK_OVERLAP';
  } else if (utcHour >= 8 && utcHour < 17) {
    session = 'LONDON';
  } else if (utcHour >= 17 && utcHour < 22) {
    session = 'NEW_YORK';
  } else {
    session = 'ASIA_PACIFIC';
  }

  return {
    marketOpen: true,
    session,
    utcTimestamp,
    reason: `FX market open (${session} session, UTC)`,
  };
}
