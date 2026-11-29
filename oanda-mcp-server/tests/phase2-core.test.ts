import { describe, expect, it } from 'vitest';
import { Decimal } from '../src/domain/decimal.js';
import {
  resolveFxConversionRate,
  validateOrderUnits,
  validatePricePrecision,
} from '../src/domain/fx-calculator.js';
import { DomainError, type ExposureReport } from '../src/domain/types.js';
import { createTestHarness } from './helpers.js';

describe('Phase 2: Decimal precision, price snapshots, FX conversions, and exposure reconciliation', () => {
  it('performs exact BigInt decimal arithmetic without IEEE-754 floating-point drift', () => {
    expect(Decimal.parse('0.1').add(Decimal.parse('0.2')).toString()).toBe('0.3');
    expect(Decimal.parse('1.27400').add(Decimal.parse('1.27420')).div(Decimal.fromInt(2), 5).toFixed(5)).toBe(
      '1.27410',
    );
    // Banker's rounding HALF_EVEN vs CEIL
    expect(Decimal.parse('2.5').round(0, 'HALF_EVEN').toString()).toBe('2');
    expect(Decimal.parse('3.5').round(0, 'HALF_EVEN').toString()).toBe('4');
    expect(Decimal.parse('10.001').toFixed(2, 'CEIL')).toBe('10.01');
    expect(Decimal.parse('-10.001').toFixed(2, 'FLOOR')).toBe('-10.01');
  });

  it('rejects incorrect unit sign, zero units, excess precision, and out-of-range sizes', async () => {
    const harness = createTestHarness();
    const instruments = await harness.transport.listInstruments();
    const gbpUsd = instruments.find((i) => i.name === 'GBP_USD')!;
    const xauUsd = instruments.find((i) => i.name === 'XAU_USD')!;

    // Wrong sign
    expect(() => validateOrderUnits('-1000', 'BUY', gbpUsd)).toThrowError(
      /BUY order for GBP_USD requires positive units/,
    );
    expect(() => validateOrderUnits('1000', 'SELL', gbpUsd)).toThrowError(
      /SELL order for GBP_USD requires negative units/,
    );
    expect(() => validateOrderUnits('0', 'BUY', gbpUsd)).toThrowError(/cannot be zero/);

    // Wrong fractional precision
    expect(() => validateOrderUnits('100.5', 'BUY', gbpUsd)).toThrowError(
      /exceeding GBP_USD tradeUnitsPrecision=0/,
    );
    expect(() => validateOrderUnits('100.0', 'BUY', gbpUsd)).toThrowError(
      /exceeding GBP_USD tradeUnitsPrecision=0/,
    );
    expect(() => validateOrderUnits('1.25', 'BUY', xauUsd)).toThrowError(
      /exceeding XAU_USD tradeUnitsPrecision=1/,
    );

    // Valid fractional precision for XAU_USD (tradeUnitsPrecision=1)
    expect(validateOrderUnits('-2.5', 'SELL', xauUsd).formattedSigned).toBe('-2.5');

    // Out-of-range order sizes
    expect(() => validateOrderUnits('0.0', 'BUY', xauUsd)).toThrowError(DomainError);
    expect(() => validateOrderUnits('20000000', 'BUY', gbpUsd)).toThrowError(
      /exceeds maximumOrderUnits/,
    );

    // Price displayPrecision validation
    expect(() => validatePricePrecision('1.274001', gbpUsd, 'limitPrice')).toThrowError(
      /exceeding GBP_USD displayPrecision=5/,
    );
    expect(() => validatePricePrecision('-1.27400', gbpUsd, 'limitPrice')).toThrowError(
      /strictly positive/,
    );
    expect(validatePricePrecision('1.27405', gbpUsd, 'limitPrice').toFixed(5)).toBe('1.27405');
  });

  it('validates direct, inverse, identity, and triangulated FX conversions and fails on missing pairs', async () => {
    const harness = createTestHarness();
    const quotes = await harness.transport.getPrices();
    const quoteMap = new Map(quotes.map((q) => [q.instrument, q]));

    // Identity
    const id = resolveFxConversionRate('GBP', 'GBP', quoteMap);
    expect(id.path.method).toBe('IDENTITY');
    expect(id.rate.toString()).toBe('1');

    // Direct: EUR -> GBP via EUR_GBP
    const direct = resolveFxConversionRate('EUR', 'GBP', quoteMap);
    expect(direct.path.method).toBe('DIRECT');
    expect(direct.path.viaInstruments).toEqual(['EUR_GBP']);
    expect(direct.rate.toFixed(5)).toBe('0.83490');

    // Inverse: USD -> GBP via GBP_USD
    const inverse = resolveFxConversionRate('USD', 'GBP', quoteMap);
    expect(inverse.path.method).toBe('INVERSE');
    expect(inverse.path.viaInstruments).toEqual(['GBP_USD']);
    // 1 / 1.27410 = 0.78486775...
    expect(inverse.rate.toFixed(6)).toBe('0.784868');

    // Triangulated: CHF -> GBP via USD_CHF and GBP_USD
    const tri = resolveFxConversionRate('CHF', 'GBP', quoteMap);
    expect(tri.path.method).toBe('TRIANGULATED_USD');
    expect(tri.path.viaInstruments).toEqual(['USD_CHF', 'GBP_USD']);

    // Missing currency throws FX_CONVERSION_UNAVAILABLE
    expect(() => resolveFxConversionRate('NZD', 'GBP', quoteMap)).toThrowError(
      /Cannot resolve FX conversion rate from NZD to GBP/,
    );
  });

  it('fetches price snapshots, uses quote cache while fresh, and marks stale quotes after TTL', async () => {
    const harness = createTestHarness();

    const first = await harness.app.getPrices({ instruments: ['GBP_USD', 'USD_JPY'] });
    const firstPrices = (first.data as { prices: Array<{ instrument: string; source: string; spreadPips: string; stale: boolean }> }).prices;
    expect(firstPrices[0]?.source).toBe('fixture');
    expect(firstPrices[0]?.spreadPips).toBe('2.0');
    expect(firstPrices[0]?.stale).toBe(false);
    expect(firstPrices[1]?.spreadPips).toBe('2.0');

    // Second call within TTL hits cache
    const second = await harness.app.getPrices({ instruments: ['GBP_USD'] });
    const secondPrices = (second.data as { prices: Array<{ source: string; stale: boolean }> }).prices;
    expect(secondPrices[0]?.source).toBe('cache');
    expect(secondPrices[0]?.stale).toBe(false);

    // Advance clock past quoteMaxAgeMs (30s) -> cache misses, transport returns stale quote
    harness.advanceMs(45_000);
    const staleRes = await harness.app.getPrices({ instruments: ['GBP_USD'] });
    const stalePrices = (staleRes.data as { prices: Array<{ source: string; stale: boolean; ageMs: number }> }).prices;
    expect(stalePrices[0]?.source).toBe('fixture');
    expect(stalePrices[0]?.stale).toBe(true);
    expect(stalePrices[0]?.ageMs).toBeGreaterThan(30_000);
  });

  it('reconciles cross-currency exposure, P&L, NAV, and margin in GBP', async () => {
    const harness = createTestHarness();
    const response = await harness.app.getExposure({ includePositionBreakdown: true });
    const data = response.data as unknown as ExposureReport;

    expect(data.accountCurrency).toBe('GBP');
    expect(data.positions).toHaveLength(4);
    expect(data.reconciliation.reconciled).toBe(true);
    expect(Decimal.parse(data.reconciliation.triangulationResidualAccountCcy).lte(Decimal.parse('0.05'))).toBe(
      true,
    );

    // Verify EUR netting: -8000 (EUR_GBP) + 5000 (EUR_USD) = -3000.00 EUR
    const eur = data.currencyExposures.find((c) => c.currency === 'EUR');
    expect(eur?.netCurrencyAmount).toBe('-3000.00');
    expect(eur?.grossCurrencyAmount).toBe('13000.00');
    expect(eur?.contributingInstruments).toEqual(['EUR_GBP', 'EUR_USD']);

    // Verify GBP netting: +10000 (GBP_USD) + 8000*0.83490 (EUR_GBP) = +16679.20 GBP
    const gbp = data.currencyExposures.find((c) => c.currency === 'GBP');
    expect(gbp?.netCurrencyAmount).toBe('16679.20');

    // Verify USD netting across 3 pairs: -12741.00 (GBP_USD) - 5318.50 (EUR_USD) + 4000.00 (USD_JPY) = -14059.50 USD
    const usd = data.currencyExposures.find((c) => c.currency === 'USD');
    expect(usd?.netCurrencyAmount).toBe('-14059.50');
    expect(usd?.contributingInstruments).toEqual(['EUR_USD', 'GBP_USD', 'USD_JPY']);

    // Verify NAV = balance + unrealized P&L
    const balance = Decimal.parse(data.reconciliation.balanceAccountCcy);
    const upl = Decimal.parse(data.reconciliation.totalUnrealizedPlAccountCcy);
    const nav = Decimal.parse(data.reconciliation.navAccountCcy);
    expect(balance.add(upl).toFixed(2)).toBe(nav.toFixed(2));
    expect(Decimal.parse(data.reconciliation.marginUsedAccountCcy).isPositive()).toBe(true);
    expect(Decimal.parse(data.reconciliation.marginAvailableAccountCcy).isPositive()).toBe(true);
  });

  it('calculates pip value, margin, and stop-loss risk in GBP accurately', async () => {
    const harness = createTestHarness();
    const res = await harness.app.calculateRisk({
      instrument: 'GBP_USD',
      side: 'BUY',
      units: '3000',
      stopLossPrice: '1.26920',
    });
    const risk = (res.data as { risk: Record<string, unknown> }).risk;
    expect(risk['pipSize']).toBe('0.0001');
    expect(risk['pipValueQuoteCcy']).toBe('0.3000');
    expect(risk['notionalAccountCcy']).toBe('3000.00');
    expect(risk['marginRequiredAccountCcy']).toBe('99.90');
    expect(risk['stopDistancePips']).toBe('50.0');
    expect(Decimal.parse(String(risk['riskAmountAccountCcy'])).gt(Decimal.ZERO)).toBe(true);
  });
});
