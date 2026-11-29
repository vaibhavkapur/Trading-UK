import { describe, expect, it } from 'vitest';
import { Decimal } from '../src/domain/decimal.js';
import { calculateDeterministicSizing } from '../src/domain/sizing.js';
import type { MarketDetails } from '../src/domain/types.js';

function makeMarket(overrides: Partial<MarketDetails> = {}): MarketDetails {
  return {
    epic: 'IX.D.FTSE.DAILY.IP',
    marketId: 'FTSE',
    instrumentName: 'FTSE 100 Cash (£10) Spread Bet',
    instrumentType: 'INDICES',
    productType: 'SPREADBET',
    expiry: 'DFB',
    currencyCode: 'GBP',
    marketStatus: 'TRADEABLE',
    bid: '8245.5',
    offer: '8246.5',
    mid: '8246',
    spread: '1',
    high: '8272.0',
    low: '8210.0',
    netChange: '18.5',
    percentageChange: '0.22',
    updateTimeUtc: '2026-11-28T10:29:59.000Z',
    freshness: {
      state: 'FRESH',
      quoteAgeMs: 1000,
      maxQuoteAgeMs: 15000,
      evaluatedAtUtc: '2026-11-28T10:30:00.000Z',
      quoteTimestampUtc: '2026-11-28T10:29:59.000Z',
      source: 'OFFLINE_FIXTURE',
    },
    streamingPricesAvailable: true,
    scalingFactor: '1',
    lotSize: '1',
    contractSize: '1',
    valueOfOnePip: '1',
    marginFactor: '0.05',
    dealingRules: {
      minDealSize: '0.5',
      maxDealSize: '100',
      sizeStepIncrement: '0.1',
      minNormalStopOrLimitDistance: '6',
      minControlledRiskStopDistance: '12',
      maxStopOrLimitDistance: '2000',
      minStepDistance: '1',
      stopDistanceUnit: 'POINTS',
      marketOrderPreference: 'AVAILABLE_DEFAULT_OFF',
    },
    tradingHoursNote: 'Synthetic fixture',
    ...overrides,
  };
}

describe('Decimal exact fixed-point arithmetic', () => {
  it('avoids IEEE-754 floating-point drift on 0.1 + 0.2', () => {
    const sum = Decimal.parse('0.1').add(Decimal.parse('0.2'));
    expect(sum.toString()).toBe('0.3');
    expect(sum.toFixed(2)).toBe('0.30');
  });

  it('supports HALF_EVEN banker rounding and HALF_UP consistently', () => {
    expect(Decimal.parse('2.225').toFixed(2, 'HALF_EVEN')).toBe('2.22');
    expect(Decimal.parse('2.235').toFixed(2, 'HALF_EVEN')).toBe('2.24');
    expect(Decimal.parse('2.225').toFixed(2, 'HALF_UP')).toBe('2.23');
    expect(Decimal.parse('-2.225').toFixed(2, 'FLOOR')).toBe('-2.23');
    expect(Decimal.parse('2.221').toFixed(2, 'CEIL')).toBe('2.23');
  });

  it('checks step multiples accurately for fractional deal sizes', () => {
    expect(Decimal.parse('2.3').isMultipleOf(Decimal.parse('0.1'))).toBe(true);
    expect(Decimal.parse('2.35').isMultipleOf(Decimal.parse('0.1'))).toBe(false);
    expect(Decimal.parse('1.5').isMultipleOf(Decimal.parse('0.5'))).toBe(true);
  });

  it('throws on invalid input or division by zero', () => {
    expect(() => Decimal.parse('12.34.56')).toThrow();
    expect(() => Decimal.parse('10').div(Decimal.ZERO)).toThrow();
  });
});

describe('Deterministic CFD and Spread-Bet sizing', () => {
  it('calculates exact Spread Bet BUY sizing with stop and limit', () => {
    const sizing = calculateDeterministicSizing({
      market: makeMarket(),
      direction: 'BUY',
      size: '2',
      stopDistancePoints: '40',
      limitDistancePoints: '80',
    });

    expect(sizing).not.toBeNull();
    expect(sizing!.referenceEntryPrice).toBe('8246.5');
    expect(sizing!.stopLevel).toBe('8206.5');
    expect(sizing!.limitLevel).toBe('8326.5');
    expect(sizing!.riskPerPointGbp).toBe('2.00');
    expect(sizing!.maxLossGbp).toBe('80.00');
    expect(sizing!.notionalExposureGbp).toBe('16493.00');
    expect(sizing!.requiredMarginGbp).toBe('824.65');
    expect(sizing!.rewardToRiskRatio).toBe('2.00');
  });

  it('calculates exact CFD SELL sizing with £10/pt contract multiplier', () => {
    const cfdMarket = makeMarket({
      epic: 'IX.D.FTSE.CFD.IP',
      productType: 'CFD',
      lotSize: '10',
      contractSize: '10',
      valueOfOnePip: '10',
      marginFactor: '0.05',
    });

    const sizing = calculateDeterministicSizing({
      market: cfdMarket,
      direction: 'SELL',
      size: '0.5',
      stopDistancePoints: '30',
      limitDistancePoints: '45',
    });

    expect(sizing).not.toBeNull();
    expect(sizing!.referenceEntryPrice).toBe('8245.5');
    expect(sizing!.stopLevel).toBe('8275.5');
    expect(sizing!.limitLevel).toBe('8200.5');
    expect(sizing!.riskPerPointGbp).toBe('5.00');
    expect(sizing!.maxLossGbp).toBe('150.00');
    expect(sizing!.notionalExposureGbp).toBe('41227.50');
    expect(sizing!.requiredMarginGbp).toBe('2061.38');
    expect(sizing!.rewardToRiskRatio).toBe('1.50');
  });
});
