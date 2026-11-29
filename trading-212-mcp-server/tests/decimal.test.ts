import { describe, expect, it } from 'vitest';
import {
  calculateNotionalGbp,
  convertQuotePriceToGbp,
  MONEY_SCALE,
  PRICE_SCALE,
  QUANTITY_SCALE,
  ScaledDecimal,
} from '../src/domain/decimal.js';

describe('ScaledDecimal exact arithmetic', () => {
  it('parses and formats exact fractional quantities without floating-point drift', () => {
    const a = ScaledDecimal.parse('0.1', QUANTITY_SCALE);
    const b = ScaledDecimal.parse('0.2', QUANTITY_SCALE);
    expect(a.add(b).toFixedString()).toBe('0.30000000');
  });

  it('applies HALF_EVEN (banker) rounding deterministically on ties', () => {
    expect(ScaledDecimal.parse('2.345', MONEY_SCALE, 'HALF_EVEN').toFixedString()).toBe('2.34');
    expect(ScaledDecimal.parse('2.355', MONEY_SCALE, 'HALF_EVEN').toFixedString()).toBe('2.36');
    expect(ScaledDecimal.parse('2.345', MONEY_SCALE, 'HALF_UP').toFixedString()).toBe('2.35');
  });

  it('detects whole vs fractional quantities accurately', () => {
    expect(ScaledDecimal.parse('5', QUANTITY_SCALE).isWholeNumber()).toBe(true);
    expect(ScaledDecimal.parse('5.00000000', QUANTITY_SCALE).isWholeNumber()).toBe(true);
    expect(ScaledDecimal.parse('5.25', QUANTITY_SCALE).isWholeNumber()).toBe(false);
  });

  it('converts GBX (pence) quotes to GBP accurately', () => {
    const pencePrice = ScaledDecimal.parse('812.50', PRICE_SCALE);
    const { priceGbp } = convertQuotePriceToGbp(pencePrice, 'GBX');
    expect(priceGbp.toFixedString()).toBe('8.1250');

    const qty = ScaledDecimal.parse('400', QUANTITY_SCALE);
    const { notionalGbp } = calculateNotionalGbp(qty, pencePrice, 'GBX');
    expect(notionalGbp.toFixedString()).toBe('3250.00');
  });

  it('rejects scientific notation, non-numeric input, and unsupported currencies', () => {
    expect(() => ScaledDecimal.parse('1e-5', QUANTITY_SCALE)).toThrow(/Scientific notation/);
    expect(() => ScaledDecimal.parse('abc', QUANTITY_SCALE)).toThrow(/Invalid decimal/);
    expect(() =>
      convertQuotePriceToGbp(ScaledDecimal.parse('100', PRICE_SCALE), 'USD'),
    ).toThrow(/Unsupported quote currency/);
  });
});
