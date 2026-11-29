import { describe, expect, it } from 'vitest';
import { convertToGbp, Decimal } from '../../src/domain/decimal.js';
import { InstrumentIdentityError, RiskLimitExceededError } from '../../src/domain/errors.js';
import {
  validateInstrumentIdentity,
  validateOrderIncrements,
} from '../../src/domain/identity.js';
import type { Instrument } from '../../src/domain/types.js';

const SAMPLE_INSTRUMENTS: Instrument[] = [
  {
    uic: 211,
    assetType: 'Stock',
    symbol: 'AZN:xlon',
    description: 'AstraZeneca PLC',
    currency: 'GBP',
    exchangeId: 'LSE',
    exchangeCountry: 'GB',
    tickSize: '0.05',
    lotSize: '1',
    pricePrecision: 2,
    quantityPrecision: 0,
    tradableAs: ['Stock'],
    quoteEntitlement: 'DELAYED_SIM',
    marketSessionTz: 'Europe/London',
  },
  {
    uic: 31,
    assetType: 'FxSpot',
    symbol: 'GBPUSD',
    description: 'GBP/USD Spot',
    currency: 'USD',
    exchangeId: 'SBFX',
    exchangeCountry: 'GB',
    tickSize: '0.00001',
    lotSize: '1000',
    pricePrecision: 5,
    quantityPrecision: 0,
    tradableAs: ['FxSpot'],
    quoteEntitlement: 'SIM_INDICATIVE',
    marketSessionTz: 'UTC',
  },
];

describe('Exact Decimal arithmetic', () => {
  it('avoids IEEE-754 floating point drift on addition and multiplication', () => {
    const sum = Decimal.parse('0.1').add('0.2');
    expect(sum.toString()).toBe('0.3');

    const notional = Decimal.parse('116.55').mul('25');
    expect(notional.toFixed(2)).toBe('2913.75');
  });

  it('supports deterministic rounding modes (HALF_EVEN, HALF_UP, FLOOR, CEIL)', () => {
    expect(Decimal.parse('2.5').round(0, 'HALF_EVEN').toString()).toBe('2');
    expect(Decimal.parse('3.5').round(0, 'HALF_EVEN').toString()).toBe('4');
    expect(Decimal.parse('2.5').round(0, 'HALF_UP').toString()).toBe('3');
    expect(Decimal.parse('-2.1').round(0, 'FLOOR').toString()).toBe('-3');
    expect(Decimal.parse('2.1').round(0, 'CEIL').toString()).toBe('3');
  });

  it('validates exact tick-size and lot-size multiples without float errors', () => {
    expect(Decimal.parse('116.55').isMultipleOf('0.05')).toBe(true);
    expect(Decimal.parse('116.53').isMultipleOf('0.05')).toBe(false);
    expect(Decimal.parse('1.27421').isMultipleOf('0.00001')).toBe(true);
    expect(Decimal.parse('1.274215').isMultipleOf('0.00001')).toBe(false);
    expect(Decimal.parse('5000').isMultipleOf('1000')).toBe(true);
    expect(Decimal.parse('1500').isMultipleOf('1000')).toBe(false);
  });

  it('converts foreign currency notional to GBP with HALF_EVEN rounding', () => {
    const gbp = convertToGbp(Decimal.parse('10000.00'), 'USD', { GBP: '1.00', USD: '0.785000' });
    expect(gbp.toFixed(2)).toBe('7850.00');
  });

  it('throws on division by zero or invalid strings', () => {
    expect(() => Decimal.parse('10').div('0', 2)).toThrow('Division by zero');
    expect(() => Decimal.parse('12.34.56')).toThrow('Invalid decimal string');
  });
});

describe('UIC / AssetType identity and increment validation', () => {
  it('accepts a valid (uic, assetType) pair', () => {
    const inst = validateInstrumentIdentity(SAMPLE_INSTRUMENTS, 211, 'Stock');
    expect(inst.symbol).toBe('AZN:xlon');
  });

  it('rejects a valid UIC paired with the wrong AssetType', () => {
    expect(() => validateInstrumentIdentity(SAMPLE_INSTRUMENTS, 211, 'FxSpot')).toThrowError(
      InstrumentIdentityError,
    );
    try {
      validateInstrumentIdentity(SAMPLE_INSTRUMENTS, 211, 'FxSpot');
    } catch (err) {
      expect((err as InstrumentIdentityError).code).toBe('UIC_ASSET_TYPE_MISMATCH');
    }
  });

  it('rejects unknown or invalid UIC values', () => {
    expect(() => validateInstrumentIdentity(SAMPLE_INSTRUMENTS, 999999, 'Stock')).toThrowError(
      InstrumentIdentityError,
    );
    expect(() => validateInstrumentIdentity(SAMPLE_INSTRUMENTS, -5, 'Stock')).toThrowError(
      InstrumentIdentityError,
    );
  });

  it('enforces exact tickSize and lotSize increments', () => {
    const azn = SAMPLE_INSTRUMENTS[0]!;
    const gbpusd = SAMPLE_INSTRUMENTS[1]!;

    expect(() => validateOrderIncrements(azn, '10', '116.55')).not.toThrow();
    expect(() => validateOrderIncrements(azn, '10', '116.52')).toThrowError(
      RiskLimitExceededError,
    );
    expect(() => validateOrderIncrements(gbpusd, '1500', '1.27420')).toThrowError(
      RiskLimitExceededError,
    );
  });
});
