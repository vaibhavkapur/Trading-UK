export type RoundingMode = 'HALF_EVEN' | 'HALF_UP' | 'FLOOR' | 'CEIL' | 'TRUNC';

const DECIMAL_PATTERN = /^([+-])?(\d+)(?:\.(\d+))?$/;

function pow10BigInt(exp: number): bigint {
  if (!Number.isInteger(exp) || exp < 0) {
    throw new RangeError(`pow10BigInt requires a non-negative integer, received ${exp}`);
  }
  return 10n ** BigInt(exp);
}

function absBigInt(n: bigint): bigint {
  return n < 0n ? -n : n;
}

function divideWithRounding(
  numerator: bigint,
  denominator: bigint,
  mode: RoundingMode,
): bigint {
  if (denominator === 0n) {
    throw new RangeError('Division by zero');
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
    case 'TRUNC':
      increment = false;
      break;
    case 'CEIL':
      increment = !negative;
      break;
    case 'FLOOR':
      increment = negative;
      break;
    case 'HALF_UP': {
      const doubled = remainder * 2n;
      increment = doubled >= absDen;
      break;
    }
    case 'HALF_EVEN': {
      const doubled = remainder * 2n;
      if (doubled > absDen) {
        increment = true;
      } else if (doubled === absDen) {
        increment = quotient % 2n === 1n;
      } else {
        increment = false;
      }
      break;
    }
  }

  const magnitude = increment ? quotient + 1n : quotient;
  return negative ? -magnitude : magnitude;
}

/**
 * Exact scaled-integer decimal backed by BigInt.
 * Prevents binary IEEE-754 floating-point drift in FX prices, units, margins, and P&L.
 */
export class Decimal {
  readonly unscaled: bigint;
  readonly scale: number;

  private constructor(unscaled: bigint, scale: number) {
    if (!Number.isInteger(scale) || scale < 0) {
      throw new RangeError(`Decimal scale must be a non-negative integer, received ${scale}`);
    }
    this.unscaled = unscaled === 0n ? 0n : unscaled;
    this.scale = scale;
  }

  static readonly ZERO = new Decimal(0n, 0);
  static readonly ONE = new Decimal(1n, 0);
  static readonly HUNDRED = new Decimal(100n, 0);

  static parse(raw: string | number): Decimal {
    const str = typeof raw === 'number' ? String(raw) : raw.trim();
    if (!Number.isFinite(Number(str)) || str.length === 0) {
      throw new RangeError(`Invalid decimal value: "${raw}"`);
    }
    const match = DECIMAL_PATTERN.exec(str);
    if (!match) {
      throw new RangeError(`Unsupported decimal format (scientific notation not allowed): "${raw}"`);
    }
    const sign = match[1] === '-' ? -1n : 1n;
    const intPart = match[2] ?? '0';
    const fracPart = match[3] ?? '';
    const digits = `${intPart}${fracPart}`;
    const unscaled = sign * BigInt(digits);
    return new Decimal(unscaled, fracPart.length);
  }

  static fromInt(value: number | bigint): Decimal {
    if (typeof value === 'number' && !Number.isInteger(value)) {
      throw new RangeError(`Expected integer, received ${value}`);
    }
    return new Decimal(BigInt(value), 0);
  }

  static pow10(exponent: number): Decimal {
    if (!Number.isInteger(exponent)) {
      throw new RangeError(`Exponent must be an integer, received ${exponent}`);
    }
    if (exponent >= 0) {
      return new Decimal(pow10BigInt(exponent), 0);
    }
    return new Decimal(1n, -exponent);
  }

  static countFractionalDigits(raw: string): number {
    const trimmed = raw.trim();
    const match = DECIMAL_PATTERN.exec(trimmed);
    if (!match) {
      throw new RangeError(`Invalid decimal string: "${raw}"`);
    }
    return (match[3] ?? '').length;
  }

  private align(other: Decimal): [bigint, bigint, number] {
    if (this.scale === other.scale) {
      return [this.unscaled, other.unscaled, this.scale];
    }
    if (this.scale > other.scale) {
      const factor = pow10BigInt(this.scale - other.scale);
      return [this.unscaled, other.unscaled * factor, this.scale];
    }
    const factor = pow10BigInt(other.scale - this.scale);
    return [this.unscaled * factor, other.unscaled, other.scale];
  }

  add(other: Decimal): Decimal {
    const [a, b, scale] = this.align(other);
    return new Decimal(a + b, scale);
  }

  sub(other: Decimal): Decimal {
    const [a, b, scale] = this.align(other);
    return new Decimal(a - b, scale);
  }

  mul(other: Decimal): Decimal {
    return new Decimal(this.unscaled * other.unscaled, this.scale + other.scale);
  }

  div(other: Decimal, targetScale = 8, rounding: RoundingMode = 'HALF_EVEN'): Decimal {
    if (other.isZero()) {
      throw new RangeError('Division by zero');
    }
    const shift = targetScale + other.scale - this.scale;
    let numerator = this.unscaled;
    let denominator = other.unscaled;
    if (shift >= 0) {
      numerator *= pow10BigInt(shift);
    } else {
      denominator *= pow10BigInt(-shift);
    }
    const q = divideWithRounding(numerator, denominator, rounding);
    return new Decimal(q, targetScale);
  }

  neg(): Decimal {
    return new Decimal(-this.unscaled, this.scale);
  }

  abs(): Decimal {
    return new Decimal(absBigInt(this.unscaled), this.scale);
  }

  round(targetScale: number, rounding: RoundingMode = 'HALF_EVEN'): Decimal {
    if (!Number.isInteger(targetScale) || targetScale < 0) {
      throw new RangeError(`targetScale must be a non-negative integer, received ${targetScale}`);
    }
    if (targetScale === this.scale) {
      return this;
    }
    if (targetScale > this.scale) {
      const factor = pow10BigInt(targetScale - this.scale);
      return new Decimal(this.unscaled * factor, targetScale);
    }
    const divisor = pow10BigInt(this.scale - targetScale);
    const rounded = divideWithRounding(this.unscaled, divisor, rounding);
    return new Decimal(rounded, targetScale);
  }

  cmp(other: Decimal): -1 | 0 | 1 {
    const [a, b] = this.align(other);
    if (a < b) return -1;
    if (a > b) return 1;
    return 0;
  }

  eq(other: Decimal): boolean {
    return this.cmp(other) === 0;
  }

  lt(other: Decimal): boolean {
    return this.cmp(other) < 0;
  }

  lte(other: Decimal): boolean {
    return this.cmp(other) <= 0;
  }

  gt(other: Decimal): boolean {
    return this.cmp(other) > 0;
  }

  gte(other: Decimal): boolean {
    return this.cmp(other) >= 0;
  }

  isZero(): boolean {
    return this.unscaled === 0n;
  }

  isPositive(): boolean {
    return this.unscaled > 0n;
  }

  isNegative(): boolean {
    return this.unscaled < 0n;
  }

  toFixed(targetScale: number, rounding: RoundingMode = 'HALF_EVEN'): string {
    const rounded = this.round(targetScale, rounding);
    const negative = rounded.unscaled < 0n;
    const absStr = absBigInt(rounded.unscaled).toString();
    if (targetScale === 0) {
      return negative && rounded.unscaled !== 0n ? `-${absStr}` : absStr;
    }
    const padded = absStr.padStart(targetScale + 1, '0');
    const intPart = padded.slice(0, padded.length - targetScale);
    const fracPart = padded.slice(padded.length - targetScale);
    return `${negative ? '-' : ''}${intPart}.${fracPart}`;
  }

  toString(): string {
    return this.toFixed(this.scale, 'TRUNC');
  }

  /**
   * Convert to JS number only for non-monetary ratios or external chart plotting.
   */
  toNumber(): number {
    return Number(this.toString());
  }
}
