/**
 * Exact fixed-point decimal arithmetic backed by BigInt.
 *
 * All monetary quantities, deal sizes, stop distances, margin calculations,
 * and exposures use exact scaled integers to prevent IEEE-754 floating-point
 * rounding drift.
 *
 * Internal canonical scale: 6 decimal places (1e6 micro-units).
 * Rounding modes: HALF_EVEN (banker's rounding, default), HALF_UP, FLOOR, CEIL.
 */

export type RoundingMode = 'HALF_EVEN' | 'HALF_UP' | 'FLOOR' | 'CEIL';

const INTERNAL_SCALE = 6;
const SCALE_FACTOR = 1_000_000n;

function pow10(exp: number): bigint {
  if (exp < 0 || !Number.isInteger(exp)) {
    throw new RangeError(`Exponent must be a non-negative integer, got ${exp}`);
  }
  return 10n ** BigInt(exp);
}

function absBigInt(value: bigint): bigint {
  return value < 0n ? -value : value;
}

function divideAndRound(numerator: bigint, denominator: bigint, mode: RoundingMode): bigint {
  if (denominator === 0n) {
    throw new RangeError('Division by zero in Decimal arithmetic');
  }
  const negative = (numerator < 0n) !== (denominator < 0n);
  const absNum = absBigInt(numerator);
  const absDen = absBigInt(denominator);
  const quotient = absNum / absDen;
  const remainder = absNum % absDen;

  if (remainder === 0n) {
    return negative ? -quotient : quotient;
  }

  let increment = false;
  switch (mode) {
    case 'FLOOR':
      increment = negative;
      break;
    case 'CEIL':
      increment = !negative;
      break;
    case 'HALF_UP':
      increment = remainder * 2n >= absDen;
      break;
    case 'HALF_EVEN': {
      const twice = remainder * 2n;
      if (twice > absDen) {
        increment = true;
      } else if (twice === absDen) {
        increment = quotient % 2n === 1n;
      }
      break;
    }
  }

  const magnitude = increment ? quotient + 1n : quotient;
  return negative ? -magnitude : magnitude;
}

export class Decimal {
  public readonly scaled: bigint;

  private constructor(scaled: bigint) {
    this.scaled = scaled;
  }

  public static readonly ZERO = new Decimal(0n);
  public static readonly ONE = new Decimal(SCALE_FACTOR);

  public static fromScaled(scaled: bigint): Decimal {
    return new Decimal(scaled);
  }

  public static parse(input: string | number | Decimal): Decimal {
    if (input instanceof Decimal) {
      return input;
    }
    const raw = typeof input === 'number' ? input.toString() : input.trim();
    if (!/^[+-]?(?:\d+\.?\d*|\.\d+)$/.test(raw)) {
      throw new RangeError(`Invalid decimal string: "${raw}"`);
    }

    const negative = raw.startsWith('-');
    const unsigned = raw.startsWith('-') || raw.startsWith('+') ? raw.slice(1) : raw;
    const [intPart = '0', fracPart = ''] = unsigned.split('.');

    if (fracPart.length <= INTERNAL_SCALE) {
      const paddedFrac = fracPart.padEnd(INTERNAL_SCALE, '0');
      const magnitude = BigInt(intPart || '0') * SCALE_FACTOR + BigInt(paddedFrac || '0');
      return new Decimal(negative ? -magnitude : magnitude);
    }

    // Round excess fractional digits using HALF_EVEN
    const extraDigits = fracPart.length - INTERNAL_SCALE;
    const fullNumber = BigInt((intPart || '0') + fracPart);
    const rounded = divideAndRound(negative ? -fullNumber : fullNumber, pow10(extraDigits), 'HALF_EVEN');
    return new Decimal(rounded);
  }

  public add(other: Decimal): Decimal {
    return new Decimal(this.scaled + other.scaled);
  }

  public sub(other: Decimal): Decimal {
    return new Decimal(this.scaled - other.scaled);
  }

  public mul(other: Decimal, rounding: RoundingMode = 'HALF_EVEN'): Decimal {
    const product = this.scaled * other.scaled;
    return new Decimal(divideAndRound(product, SCALE_FACTOR, rounding));
  }

  public div(other: Decimal, rounding: RoundingMode = 'HALF_EVEN'): Decimal {
    if (other.scaled === 0n) {
      throw new RangeError('Division by zero in Decimal.div');
    }
    const numerator = this.scaled * SCALE_FACTOR;
    return new Decimal(divideAndRound(numerator, other.scaled, rounding));
  }

  public abs(): Decimal {
    return new Decimal(absBigInt(this.scaled));
  }

  public neg(): Decimal {
    return new Decimal(-this.scaled);
  }

  public compareTo(other: Decimal): -1 | 0 | 1 {
    if (this.scaled < other.scaled) return -1;
    if (this.scaled > other.scaled) return 1;
    return 0;
  }

  public eq(other: Decimal): boolean {
    return this.scaled === other.scaled;
  }

  public gt(other: Decimal): boolean {
    return this.scaled > other.scaled;
  }

  public gte(other: Decimal): boolean {
    return this.scaled >= other.scaled;
  }

  public lt(other: Decimal): boolean {
    return this.scaled < other.scaled;
  }

  public lte(other: Decimal): boolean {
    return this.scaled <= other.scaled;
  }

  public isPositive(): boolean {
    return this.scaled > 0n;
  }

  public isZero(): boolean {
    return this.scaled === 0n;
  }

  public isMultipleOf(step: Decimal): boolean {
    if (!step.isPositive()) {
      throw new RangeError('Step must be positive');
    }
    return this.scaled % step.scaled === 0n;
  }

  public round(decimals: number, mode: RoundingMode = 'HALF_EVEN'): Decimal {
    if (decimals < 0 || decimals > INTERNAL_SCALE || !Number.isInteger(decimals)) {
      throw new RangeError(`Rounding decimals must be integer in [0, ${INTERNAL_SCALE}]`);
    }
    if (decimals === INTERNAL_SCALE) {
      return this;
    }
    const factor = pow10(INTERNAL_SCALE - decimals);
    const roundedUnits = divideAndRound(this.scaled, factor, mode);
    return new Decimal(roundedUnits * factor);
  }

  public toFixed(decimals = 2, mode: RoundingMode = 'HALF_EVEN'): string {
    const rounded = this.round(decimals, mode);
    const negative = rounded.scaled < 0n;
    const absVal = absBigInt(rounded.scaled);
    const intPart = absVal / SCALE_FACTOR;
    const fracScaled = absVal % SCALE_FACTOR;

    if (decimals === 0) {
      return `${negative ? '-' : ''}${intPart.toString()}`;
    }

    const fracStr = fracScaled
      .toString()
      .padStart(INTERNAL_SCALE, '0')
      .slice(0, decimals);
    return `${negative ? '-' : ''}${intPart.toString()}.${fracStr}`;
  }

  public toString(): string {
    const negative = this.scaled < 0n;
    const absVal = absBigInt(this.scaled);
    const intPart = absVal / SCALE_FACTOR;
    const fracScaled = absVal % SCALE_FACTOR;
    if (fracScaled === 0n) {
      return `${negative ? '-' : ''}${intPart.toString()}`;
    }
    const fracStr = fracScaled.toString().padStart(INTERNAL_SCALE, '0').replace(/0+$/, '');
    return `${negative ? '-' : ''}${intPart.toString()}.${fracStr}`;
  }

  public toNumber(): number {
    return Number(this.toString());
  }
}

export function decimalStringSchema(label: string) {
  return (val: string) => {
    try {
      Decimal.parse(val);
      return true;
    } catch {
      return false;
    }
  };
}
