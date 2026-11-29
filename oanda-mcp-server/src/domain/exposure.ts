import { Decimal } from './decimal.js';
import { resolveFxConversionRate } from './fx-calculator.js';
import {
  DomainError,
  type AccountSnapshot,
  type CurrencyExposureSummary,
  type ExposureReport,
  type InstrumentSpec,
  type PositionExposure,
  type PriceQuote,
} from './types.js';

interface CurrencyAccumulator {
  net: Decimal;
  gross: Decimal;
  instruments: Set<string>;
}

/**
 * Reconciles multi-currency FX positions into per-currency net/gross exposures,
 * account-currency (GBP) valuation, unrealized P&L, margin utilization, and cross-currency identity proof.
 */
export function computeExposureReport(
  account: AccountSnapshot,
  instrumentsByName: ReadonlyMap<string, InstrumentSpec>,
  quotesByInstrument: ReadonlyMap<string, PriceQuote>,
  asOf: string,
): ExposureReport {
  const accountCcy = account.currency.toUpperCase();
  const balance = Decimal.parse(account.balance);

  const positionExposures: PositionExposure[] = [];
  const currencyMap = new Map<string, CurrencyAccumulator>();

  let totalUnrealizedPl = Decimal.ZERO;
  let totalMarginUsed = Decimal.ZERO;
  let grossPositionNotional = Decimal.ZERO;
  let totalTriangulationBasis = Decimal.ZERO;

  const addCurrencyLeg = (ccy: string, signedAmount: Decimal, instrument: string): void => {
    let acc = currencyMap.get(ccy);
    if (!acc) {
      acc = { net: Decimal.ZERO, gross: Decimal.ZERO, instruments: new Set<string>() };
      currencyMap.set(ccy, acc);
    }
    acc.net = acc.net.add(signedAmount);
    acc.gross = acc.gross.add(signedAmount.abs());
    acc.instruments.add(instrument);
  };

  for (const pos of account.positions) {
    const spec = instrumentsByName.get(pos.instrument);
    if (!spec) {
      throw new DomainError(
        'INSTRUMENT_NOT_FOUND',
        `Open position references unknown instrument "${pos.instrument}"`,
        { instrument: pos.instrument },
      );
    }
    const quote = quotesByInstrument.get(pos.instrument);
    if (!quote) {
      throw new DomainError(
        'FX_CONVERSION_UNAVAILABLE',
        `Missing price quote for open position "${pos.instrument}"`,
        { instrument: pos.instrument },
      );
    }

    const units = Decimal.parse(pos.units);
    if (units.isZero()) {
      continue;
    }

    const side: 'LONG' | 'SHORT' = units.isPositive() ? 'LONG' : 'SHORT';
    const absUnits = units.abs();
    const avgPrice = Decimal.parse(pos.averagePrice);
    const markPrice = Decimal.parse(side === 'LONG' ? quote.bid : quote.ask);
    const midPrice = Decimal.parse(quote.mid);

    // Base and quote legs: a long position in BASE_QUOTE is +units BASE and -(units * mid) QUOTE
    const baseAmount = units;
    const quoteAmount = units.neg().mul(midPrice);

    addCurrencyLeg(spec.baseCurrency, baseAmount, spec.name);
    addCurrencyLeg(spec.quoteCurrency, quoteAmount, spec.name);

    const baseToAccount = resolveFxConversionRate(spec.baseCurrency, accountCcy, quotesByInstrument);
    const quoteToAccount = resolveFxConversionRate(spec.quoteCurrency, accountCcy, quotesByInstrument);

    const notionalAccountCcy = absUnits.mul(baseToAccount.rate);
    const signedBaseAccountCcy = baseAmount.mul(baseToAccount.rate);
    const signedQuoteAccountCcy = quoteAmount.mul(quoteToAccount.rate);
    const triangulationBasis = signedBaseAccountCcy.add(signedQuoteAccountCcy);

    // Unrealized P&L in quote currency: units * (markPrice - averagePrice)
    const unrealizedPlQuote = units.mul(markPrice.sub(avgPrice));
    const unrealizedPlAccount = unrealizedPlQuote.mul(quoteToAccount.rate);

    const marginRate = Decimal.parse(spec.marginRate);
    const marginRequired = notionalAccountCcy.mul(marginRate).round(2, 'CEIL');

    totalUnrealizedPl = totalUnrealizedPl.add(unrealizedPlAccount);
    totalMarginUsed = totalMarginUsed.add(marginRequired);
    grossPositionNotional = grossPositionNotional.add(notionalAccountCcy);
    totalTriangulationBasis = totalTriangulationBasis.add(triangulationBasis);

    positionExposures.push({
      instrument: spec.name,
      side,
      units: units.toFixed(spec.tradeUnitsPrecision, 'TRUNC'),
      baseCurrency: spec.baseCurrency,
      quoteCurrency: spec.quoteCurrency,
      averagePrice: avgPrice.toFixed(spec.displayPrecision, 'HALF_EVEN'),
      markPrice: markPrice.toFixed(spec.displayPrecision, 'HALF_EVEN'),
      midPrice: midPrice.toFixed(spec.displayPrecision + 1, 'HALF_EVEN'),
      baseAmount: baseAmount.toFixed(2, 'HALF_EVEN'),
      quoteAmount: quoteAmount.toFixed(2, 'HALF_EVEN'),
      notionalAccountCcy: notionalAccountCcy.toFixed(2, 'HALF_EVEN'),
      quoteLegAccountCcy: signedQuoteAccountCcy.toFixed(2, 'HALF_EVEN'),
      triangulationBasisAccountCcy: triangulationBasis.toFixed(4, 'HALF_EVEN'),
      unrealizedPlQuoteCcy: unrealizedPlQuote.toFixed(2, 'HALF_EVEN'),
      unrealizedPlAccountCcy: unrealizedPlAccount.toFixed(2, 'HALF_EVEN'),
      marginRequiredAccountCcy: marginRequired.toFixed(2, 'CEIL'),
      conversionPath: quoteToAccount.path,
    });
  }

  // Per-currency netted exposures converted to account currency
  const currencyExposures: CurrencyExposureSummary[] = [];
  let sumNetAccountCcyEquivalents = Decimal.ZERO;

  const sortedCurrencies = [...currencyMap.keys()].sort((a, b) => {
    if (a === accountCcy) return -1;
    if (b === accountCcy) return 1;
    return a.localeCompare(b);
  });

  for (const ccy of sortedCurrencies) {
    const acc = currencyMap.get(ccy)!;
    const conv = resolveFxConversionRate(ccy, accountCcy, quotesByInstrument);
    const netAccountEq = acc.net.mul(conv.rate);
    const grossAccountEq = acc.gross.mul(conv.rate);
    sumNetAccountCcyEquivalents = sumNetAccountCcyEquivalents.add(netAccountEq);

    currencyExposures.push({
      currency: ccy,
      netCurrencyAmount: acc.net.toFixed(2, 'HALF_EVEN'),
      grossCurrencyAmount: acc.gross.toFixed(2, 'HALF_EVEN'),
      netAccountCcyEquivalent: netAccountEq.toFixed(2, 'HALF_EVEN'),
      grossAccountCcyEquivalent: grossAccountEq.toFixed(2, 'HALF_EVEN'),
      contributingInstruments: [...acc.instruments].sort(),
    });
  }

  const nav = balance.add(totalUnrealizedPl);
  const marginAvailable = nav.sub(totalMarginUsed);
  const marginUtilPct = nav.isPositive()
    ? totalMarginUsed.mul(Decimal.HUNDRED).div(nav, 2, 'CEIL')
    : Decimal.ZERO;

  // Cross-currency conservation check:
  // Sum of all net currency equivalents in account currency must equal total triangulation basis
  // within exact rounding tolerance (<= 0.05 GBP).
  const residual = sumNetAccountCcyEquivalents.sub(totalTriangulationBasis).abs();
  const tolerance = Decimal.parse('0.05');
  const reconciled = residual.lte(tolerance);

  return {
    accountId: account.accountId,
    accountCurrency: accountCcy,
    asOf,
    lastTransactionID: account.lastTransactionID,
    positions: positionExposures,
    currencyExposures,
    reconciliation: {
      reconciled,
      accountCurrency: accountCcy,
      balanceAccountCcy: balance.toFixed(2, 'HALF_EVEN'),
      totalUnrealizedPlAccountCcy: totalUnrealizedPl.toFixed(2, 'HALF_EVEN'),
      navAccountCcy: nav.toFixed(2, 'HALF_EVEN'),
      grossPositionNotionalAccountCcy: grossPositionNotional.toFixed(2, 'HALF_EVEN'),
      sumOfNetCurrencyEquivalentsAccountCcy: sumNetAccountCcyEquivalents.toFixed(2, 'HALF_EVEN'),
      triangulationResidualAccountCcy: residual.toFixed(4, 'HALF_EVEN'),
      toleranceAccountCcy: tolerance.toFixed(2, 'HALF_EVEN'),
      marginUsedAccountCcy: totalMarginUsed.toFixed(2, 'CEIL'),
      marginAvailableAccountCcy: marginAvailable.toFixed(2, 'HALF_EVEN'),
      marginUtilizationPct: marginUtilPct.toFixed(2, 'CEIL'),
    },
  };
}
