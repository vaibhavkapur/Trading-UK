import { Decimal } from './decimal.js';
import {
  DomainError,
  type ConversionPath,
  type InstrumentSpec,
  type OrderSide,
  type PriceQuote,
  type RiskCalculationResult,
} from './types.js';

export interface ValidatedUnits {
  signedUnits: Decimal;
  absUnits: Decimal;
  formattedSigned: string;
}

/**
 * Validates signed order units against side, instrument tradeUnitsPrecision,
 * minimumTradeSize, and maximumOrderUnits.
 */
export function validateOrderUnits(
  rawUnits: string,
  side: OrderSide,
  instrument: InstrumentSpec,
): ValidatedUnits {
  const trimmed = rawUnits.trim();
  let parsed: Decimal;
  let fractionalDigits: number;
  try {
    parsed = Decimal.parse(trimmed);
    fractionalDigits = Decimal.countFractionalDigits(trimmed);
  } catch {
    throw new DomainError(
      'INVALID_UNIT_PRECISION',
      `Units "${rawUnits}" is not a valid decimal quantity for ${instrument.name}`,
      { instrument: instrument.name, units: rawUnits },
    );
  }

  if (parsed.isZero()) {
    throw new DomainError('INVALID_UNIT_SIGN', 'Order units cannot be zero', {
      instrument: instrument.name,
      side,
      units: rawUnits,
    });
  }

  if (side === 'BUY' && parsed.isNegative()) {
    throw new DomainError(
      'INVALID_UNIT_SIGN',
      `BUY order for ${instrument.name} requires positive units (received "${rawUnits}")`,
      { instrument: instrument.name, side, units: rawUnits },
    );
  }

  if (side === 'SELL' && parsed.isPositive()) {
    throw new DomainError(
      'INVALID_UNIT_SIGN',
      `SELL order for ${instrument.name} requires negative units (received "${rawUnits}")`,
      { instrument: instrument.name, side, units: rawUnits },
    );
  }

  if (fractionalDigits > instrument.tradeUnitsPrecision) {
    throw new DomainError(
      'INVALID_UNIT_PRECISION',
      `Units "${rawUnits}" has ${fractionalDigits} fractional digits, exceeding ${instrument.name} tradeUnitsPrecision=${instrument.tradeUnitsPrecision}`,
      {
        instrument: instrument.name,
        units: rawUnits,
        fractionalDigits,
        tradeUnitsPrecision: instrument.tradeUnitsPrecision,
      },
    );
  }

  const absUnits = parsed.abs();
  const minSize = Decimal.parse(instrument.minimumTradeSize);
  const maxSize = Decimal.parse(instrument.maximumOrderUnits);

  if (absUnits.lt(minSize)) {
    throw new DomainError(
      'INVALID_ORDER_SIZE',
      `Order size ${absUnits.toString()} is below minimumTradeSize=${instrument.minimumTradeSize} for ${instrument.name}`,
      { instrument: instrument.name, units: rawUnits, minimumTradeSize: instrument.minimumTradeSize },
    );
  }

  if (absUnits.gt(maxSize)) {
    throw new DomainError(
      'INVALID_ORDER_SIZE',
      `Order size ${absUnits.toString()} exceeds maximumOrderUnits=${instrument.maximumOrderUnits} for ${instrument.name}`,
      { instrument: instrument.name, units: rawUnits, maximumOrderUnits: instrument.maximumOrderUnits },
    );
  }

  return {
    signedUnits: parsed,
    absUnits,
    formattedSigned: parsed.toFixed(instrument.tradeUnitsPrecision, 'TRUNC'),
  };
}

/**
 * Validates that a price string matches the instrument's displayPrecision and is strictly positive.
 */
export function validatePricePrecision(
  rawPrice: string,
  instrument: InstrumentSpec,
  fieldName = 'price',
): Decimal {
  const trimmed = rawPrice.trim();
  let parsed: Decimal;
  let fractionalDigits: number;
  try {
    parsed = Decimal.parse(trimmed);
    fractionalDigits = Decimal.countFractionalDigits(trimmed);
  } catch {
    throw new DomainError(
      'INVALID_PRICE_PRECISION',
      `${fieldName} "${rawPrice}" is not a valid decimal price for ${instrument.name}`,
      { instrument: instrument.name, fieldName, rawPrice },
    );
  }

  if (parsed.lte(Decimal.ZERO)) {
    throw new DomainError(
      'INVALID_PRICE_PRECISION',
      `${fieldName} must be strictly positive for ${instrument.name}`,
      { instrument: instrument.name, fieldName, rawPrice },
    );
  }

  if (fractionalDigits > instrument.displayPrecision) {
    throw new DomainError(
      'INVALID_PRICE_PRECISION',
      `${fieldName} "${rawPrice}" has ${fractionalDigits} decimal places, exceeding ${instrument.name} displayPrecision=${instrument.displayPrecision}`,
      {
        instrument: instrument.name,
        fieldName,
        rawPrice,
        fractionalDigits,
        displayPrecision: instrument.displayPrecision,
      },
    );
  }

  return parsed;
}

function findPairMid(
  base: string,
  quote: string,
  quotesByInstrument: ReadonlyMap<string, PriceQuote>,
): { instrument: string; mid: Decimal } | undefined {
  const name = `${base}_${quote}`;
  const q = quotesByInstrument.get(name);
  if (!q) {
    return undefined;
  }
  return { instrument: name, mid: Decimal.parse(q.mid) };
}

/**
 * Resolves exact FX conversion rate from `fromCurrency` to `toCurrency` using
 * identity, direct pair, inverse pair, or USD triangulation.
 */
export function resolveFxConversionRate(
  fromCurrency: string,
  toCurrency: string,
  quotesByInstrument: ReadonlyMap<string, PriceQuote>,
): { rate: Decimal; path: ConversionPath } {
  const from = fromCurrency.toUpperCase();
  const to = toCurrency.toUpperCase();

  if (from === to) {
    return {
      rate: Decimal.ONE,
      path: {
        fromCurrency: from,
        toCurrency: to,
        rate: '1.00000000',
        method: 'IDENTITY',
        viaInstruments: [],
      },
    };
  }

  const direct = findPairMid(from, to, quotesByInstrument);
  if (direct) {
    return {
      rate: direct.mid,
      path: {
        fromCurrency: from,
        toCurrency: to,
        rate: direct.mid.toFixed(8, 'HALF_EVEN'),
        method: 'DIRECT',
        viaInstruments: [direct.instrument],
      },
    };
  }

  const inverse = findPairMid(to, from, quotesByInstrument);
  if (inverse) {
    const rate = Decimal.ONE.div(inverse.mid, 8, 'HALF_EVEN');
    return {
      rate,
      path: {
        fromCurrency: from,
        toCurrency: to,
        rate: rate.toFixed(8, 'HALF_EVEN'),
        method: 'INVERSE',
        viaInstruments: [inverse.instrument],
      },
    };
  }

  // Triangulate via USD if neither currency is USD
  if (from !== 'USD' && to !== 'USD') {
    const leg1Direct = findPairMid(from, 'USD', quotesByInstrument);
    const leg1Inverse = leg1Direct ? undefined : findPairMid('USD', from, quotesByInstrument);
    const leg2Direct = findPairMid('USD', to, quotesByInstrument);
    const leg2Inverse = leg2Direct ? undefined : findPairMid(to, 'USD', quotesByInstrument);

    const rateToUsd = leg1Direct
      ? leg1Direct.mid
      : leg1Inverse
        ? Decimal.ONE.div(leg1Inverse.mid, 10, 'HALF_EVEN')
        : undefined;

    const rateUsdToTarget = leg2Direct
      ? leg2Direct.mid
      : leg2Inverse
        ? Decimal.ONE.div(leg2Inverse.mid, 10, 'HALF_EVEN')
        : undefined;

    if (rateToUsd && rateUsdToTarget) {
      const combined = rateToUsd.mul(rateUsdToTarget).round(8, 'HALF_EVEN');
      const via = [
        (leg1Direct ?? leg1Inverse)!.instrument,
        (leg2Direct ?? leg2Inverse)!.instrument,
      ];
      return {
        rate: combined,
        path: {
          fromCurrency: from,
          toCurrency: to,
          rate: combined.toFixed(8, 'HALF_EVEN'),
          method: 'TRIANGULATED_USD',
          viaInstruments: via,
        },
      };
    }
  }

  throw new DomainError(
    'FX_CONVERSION_UNAVAILABLE',
    `Cannot resolve FX conversion rate from ${from} to ${to} with current quotes`,
    { fromCurrency: from, toCurrency: to, availablePairs: [...quotesByInstrument.keys()] },
  );
}

export interface CalculateRiskParams {
  instrument: InstrumentSpec;
  side: OrderSide;
  units: string;
  quote: PriceQuote;
  quotesByInstrument: ReadonlyMap<string, PriceQuote>;
  accountCurrency: string;
  accountNavAccountCcy?: Decimal;
  entryPriceOverride?: string;
  stopLossPrice?: string;
}

/**
 * Calculates pip value, notional exposure, conservative margin requirement, and optional stop-loss risk
 * in the account currency using exact BigInt decimal arithmetic.
 */
export function calculateFxRisk(params: CalculateRiskParams): RiskCalculationResult {
  const { instrument, side, quote, quotesByInstrument, accountCurrency } = params;
  const validatedUnits = validateOrderUnits(params.units, side, instrument);

  const entryPrice = params.entryPriceOverride
    ? validatePricePrecision(params.entryPriceOverride, instrument, 'entryPrice')
    : Decimal.parse(side === 'BUY' ? quote.ask : quote.bid);

  const pipSize = Decimal.pow10(instrument.pipLocation);
  const pipValueQuoteCcy = validatedUnits.absUnits.mul(pipSize);

  const quoteToAccount = resolveFxConversionRate(
    instrument.quoteCurrency,
    accountCurrency,
    quotesByInstrument,
  );
  const baseToAccount = resolveFxConversionRate(
    instrument.baseCurrency,
    accountCurrency,
    quotesByInstrument,
  );

  const pipValueAccountCcy = pipValueQuoteCcy.mul(quoteToAccount.rate);
  const notionalAccountCcy = validatedUnits.absUnits.mul(baseToAccount.rate);
  const marginRate = Decimal.parse(instrument.marginRate);
  const marginRequiredAccountCcy = notionalAccountCcy.mul(marginRate);

  let stopDistancePips: string | undefined;
  let riskAmountAccountCcy: string | undefined;
  let riskPctOfNav: string | undefined;
  let validatedStopLoss: string | undefined;

  if (params.stopLossPrice !== undefined) {
    const sl = validatePricePrecision(params.stopLossPrice, instrument, 'stopLossPrice');
    if (side === 'BUY' && sl.gte(entryPrice)) {
      throw new DomainError(
        'INVALID_PRICE_PRECISION',
        `BUY stopLossPrice (${sl.toString()}) must be strictly below entryPrice (${entryPrice.toString()})`,
        { side, entryPrice: entryPrice.toString(), stopLossPrice: sl.toString() },
      );
    }
    if (side === 'SELL' && sl.lte(entryPrice)) {
      throw new DomainError(
        'INVALID_PRICE_PRECISION',
        `SELL stopLossPrice (${sl.toString()}) must be strictly above entryPrice (${entryPrice.toString()})`,
        { side, entryPrice: entryPrice.toString(), stopLossPrice: sl.toString() },
      );
    }
    const priceDiff = entryPrice.sub(sl).abs();
    const pips = priceDiff.div(pipSize, 1, 'HALF_UP');
    const lossQuoteCcy = priceDiff.mul(validatedUnits.absUnits);
    const lossAccountCcy = lossQuoteCcy.mul(quoteToAccount.rate);

    validatedStopLoss = sl.toFixed(instrument.displayPrecision, 'HALF_EVEN');
    stopDistancePips = pips.toFixed(1, 'HALF_UP');
    riskAmountAccountCcy = lossAccountCcy.toFixed(2, 'CEIL');

    if (params.accountNavAccountCcy && params.accountNavAccountCcy.isPositive()) {
      riskPctOfNav = lossAccountCcy
        .mul(Decimal.HUNDRED)
        .div(params.accountNavAccountCcy, 2, 'CEIL')
        .toFixed(2, 'CEIL');
    }
  }

  return {
    instrument: instrument.name,
    accountCurrency,
    side,
    units: validatedUnits.formattedSigned,
    entryPrice: entryPrice.toFixed(instrument.displayPrecision, 'HALF_EVEN'),
    stopLossPrice: validatedStopLoss,
    pipSize: pipSize.toString(),
    pipValueQuoteCcy: pipValueQuoteCcy.toFixed(4, 'HALF_EVEN'),
    pipValueAccountCcy: pipValueAccountCcy.toFixed(4, 'HALF_EVEN'),
    notionalAccountCcy: notionalAccountCcy.toFixed(2, 'HALF_EVEN'),
    marginRequiredAccountCcy: marginRequiredAccountCcy.toFixed(2, 'CEIL'),
    stopDistancePips,
    riskAmountAccountCcy,
    riskPctOfNav,
    conversionPath: quoteToAccount.path,
    roundingPolicy: 'Valuation/P&L: HALF_EVEN (2dp); Margin & Risk: CEIL (2dp); Pip distance: HALF_UP (1dp)',
  };
}
