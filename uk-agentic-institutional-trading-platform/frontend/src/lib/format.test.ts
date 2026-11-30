import { describe, expect, it } from 'vitest';
import {
  DASH, formatAuto, formatBps, formatDate, formatFixed, formatLondon, formatLondonTime, formatMoney, formatNumber,
  formatPercentFraction, formatPercentValue, formatPrice, formatQuantity, formatSignedMoney, humanizeKey, parseDecimal,
  signOf, sumDecimals,
} from './format';

describe('decimal-safe number formatting', () => {
  it('groups thousands and fixes decimals without going through a float', () => {
    expect(formatFixed('9999288.68')).toBe('9,999,288.68');
    expect(formatFixed('1234567890123456789.125', 2)).toBe('1,234,567,890,123,456,789.13');
    expect(formatFixed('0.1', 2)).toBe('0.10');
    expect(formatFixed('1200', 0)).toBe('1,200');
  });

  it('rounds half away from zero on the digits', () => {
    expect(formatFixed('2.675', 2)).toBe('2.68'); // a float would give 2.67
    expect(formatFixed('-2.675', 2)).toBe('-2.68');
    expect(formatFixed('1.005', 2)).toBe('1.01');
    expect(formatFixed('0.004', 2)).toBe('0.00');
    expect(formatFixed('-0.004', 2)).toBe('0.00'); // no negative zero
  });

  it('shows a dash for missing or non-numeric values instead of inventing a number', () => {
    expect(formatFixed(null)).toBe(DASH);
    expect(formatFixed(undefined)).toBe(DASH);
    expect(formatFixed('')).toBe(DASH);
    expect(formatFixed('n/a')).toBe(DASH);
    expect(formatMoney(null, 'GBP')).toBe(DASH);
    expect(formatPrice(null, 'GBX')).toBe(DASH);
  });

  it('handles JSON numbers, including exponent notation', () => {
    expect(formatFixed(0.7464926715167103, 4)).toBe('0.7465');
    expect(formatFixed(1.2278178473934531e-11, 4)).toBe('0.0000');
    expect(formatNumber(-0.19054430836477937, 6)).toBe('-0.190544');
    expect(parseDecimal('1e3')).toEqual({ neg: false, digits: 1000n, scale: 0 });
  });

  it('keeps GBX and GBP explicit', () => {
    expect(formatPrice('10412', 'GBX')).toBe('10,412.00 GBX');
    expect(formatPrice('879.8', 'GBX')).toBe('879.80 GBX');
    expect(formatPrice('10414.000000', 'GBX')).toBe('10,414.00 GBX');
    expect(formatPrice('10414.3603', 'GBX')).toBe('10,414.3603 GBX');
    expect(formatPrice('1.2648', 'USD', 4)).toBe('1.2648 USD');
    expect(formatMoney('1582624.00', 'GBP')).toBe('GBP 1,582,624.00');
    expect(formatMoney('4.323944', 'GBP', 4)).toBe('GBP 4.3239');
  });

  it('signs profit and loss', () => {
    expect(formatSignedMoney('57656.00', 'GBP')).toBe('GBP +57,656.00');
    expect(formatSignedMoney('-1573885.42', 'GBP')).toBe('GBP -1,573,885.42');
    expect(formatSignedMoney('0.00', 'GBP')).toBe('GBP 0.00');
    expect(signOf('-0.00')).toBe(0);
    expect(signOf('-12.5')).toBe(-1);
    expect(signOf('3')).toBe(1);
  });

  it('formats percentages, basis points and quantities', () => {
    expect(formatPercentValue('15.82736583218637508123227821', 2)).toBe('15.83%');
    expect(formatPercentFraction(0.15827365832186377, 2)).toBe('15.83%');
    expect(formatPercentFraction('0.0134', 2, { signed: true })).toBe('+1.34%');
    expect(formatPercentFraction(0.99, 0)).toBe('99%');
    expect(formatBps('1.9209', 4)).toBe('1.9209 bps');
    expect(formatQuantity('1200')).toBe('1,200');
    expect(formatQuantity('0.5')).toBe('0.5');
    expect(formatAuto('540000.00', 0, 6)).toBe('540,000');
  });

  it('sums decimal strings exactly', () => {
    expect(sumDecimals(['0.1', '0.2'])).toBe('0.3');
    expect(sumDecimals(['349860.00', '1671198.97', '513833.99'])).toBe('2534892.96');
    expect(sumDecimals(['-5.50', '2.25', null])).toBe('-3.25');
  });
});

describe('London time', () => {
  it('labels winter time GMT and summer time BST', () => {
    expect(formatLondon('2026-11-30T09:30:04Z')).toBe('30 Nov 2026 09:30:04 GMT');
    expect(formatLondon('2026-06-15T15:30:00Z')).toBe('15 Jun 2026 16:30:00 BST');
    expect(formatLondon('2026-06-15T16:30:00+01:00')).toBe('15 Jun 2026 16:30:00 BST');
  });

  it('accepts the six-digit fractions the API emits and can show milliseconds', () => {
    expect(formatLondon('2026-11-30T09:30:00.500000+00:00')).toBe('30 Nov 2026 09:30:00 GMT');
    expect(formatLondonTime('2026-11-30T09:30:04.002Z', { millis: true })).toBe('09:30:04.002 GMT');
    expect(formatLondon('2026-11-30T09:30:04Z', { seconds: false })).toBe('30 Nov 2026 09:30 GMT');
  });

  it('leaves calendar dates alone and never invents a time', () => {
    expect(formatDate('2026-06-15')).toBe('15 Jun 2026');
    expect(formatLondon(null)).toBe(DASH);
    expect(formatLondon('not a date')).toBe('not a date');
  });
});

describe('labels', () => {
  it('humanises API keys with their unit', () => {
    expect(humanizeKey('market_value_base')).toBe('Market value (base ccy)');
    expect(humanizeKey('transaction_costs_gbp')).toBe('Transaction costs (GBP)');
    expect(humanizeKey('one_way_latency_us')).toBe('One way latency (µs)');
    expect(humanizeKey('nav_base')).toBe('NAV (base ccy)');
  });
});
