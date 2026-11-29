export type RoundingMode = 'HALF_EVEN' | 'HALF_UP' | 'FLOOR' | 'CEIL';

const DECIMAL_REGEX = /^[+-]?(?:\d+\.?\d*|\.\d+)$/;

function pow10(n: number): bigint {
  if (n < 0 || !Number.isInteger(n)) {
    throw new Error(`Invalid decimal power: ${n}`);
  }
  return 10n ** BigInt(n);
}

function absBigInt(v: bigint): bigint {
  return v < 0n ? -v : v;
}

/**
 * Exact scaled-integer decimal value object backed by BigInt.
 * Prevents binary floating-point drift for prices, quantities, cash balances, and P&L.
 */
export class Decimal {
  public readonly unscaled: bigint;
  public readonly scale: number;

  private constructor(unscaled: bigint, scale: number) {
    if (!Number.isInteger(scale) || scale < 0) {
      throw new Error(`Decimal scale must be a non-negative integer, got ${scale}`);
    }
    this.unscaled = unscaled;
    this.scale = scale;
  }

  public static readonly ZERO = new Decimal(0n, 0);
  public static readonly ONE = new Decimal(1n, 0);

  public static from(value: string | number | bigint | Decimal): Decimal {
    if (value instanceof Decimal) {
      return value;
    }
    if (typeof value === 'bigint') {
      return new Decimal(value, 0);
    }
    if (typeof value === 'number') {
      if (!Number.isFinite(value)) {
        throw new Error(`Cannot construct Decimal from non-finite number: ${value}`);
      }
      return Decimal.parse(value.toString());
    }
    return Decimal.parse(value);
  }

  public static parse(raw: string): Decimal {
    const trimmed = raw.trim();
    if (!DECIMAL_REGEX.test(trimmed)) {
      throw new Error(`Invalid decimal string: "${raw}"`);
    }
    const negative = trimmed.startsWith('-');
    const unsigned = trimmed.replace(/^[+-]/, '');
    const parts = unsigned.split('.');
    const intPart = parts[0] ?? '0';
    const fracPart = parts[1] ?? '';
    const scale = fracPart.length;
    const combined = `${intPart || '0'}${fracPart}`;
    const magnitude = BigInt(combined);
    const unscaled = negative && magnitude !== 0n ? -magnitude : magnitude;
    return new Decimal(unscaled, scale);
  }

  public normalize(): Decimal {
    if (this.unscaled === 0n) {
      return Decimal.ZERO;
    }
    let u = this.unscaled;
    let s = this.scale;
    while (s > 0 && u % 10n === 0n) {
      u /= 10n;
      s -= 1;
    }
    return new Decimal(u, s);
  }

  private align(other: Decimal): [bigint, bigint, number] {
    const targetScale = Math.max(this.scale, other.scale);
    const a = this.unscaled * pow10(targetScale - this.scale);
    const b = other.unscaled * pow10(targetScale - other.scale);
    return [a, b, targetScale];
  }

  public add(other: Decimal | string | number): Decimal {
    const o = Decimal.from(other);
    const [a, b, s] = this.align(o);
    return new Decimal(a + b, s);
  }

  public sub(other: Decimal | string | number): Decimal {
    const o = Decimal.from(other);
    const [a, b, s] = this.align(o);
    return new Decimal(a - b, s);
  }

  public mul(other: Decimal | string | number): Decimal {
    const o = Decimal.from(other);
    return new Decimal(this.unscaled * o.unscaled, this.scale + o.scale);
  }

  public div(
    other: Decimal | string | number,
    targetScale: number,
    mode: RoundingMode = 'HALF_EVEN',
  ): Decimal {
    const o = Decimal.from(other);
    if (o.unscaled === 0n) {
      throw new Error('Division by zero in Decimal.div');
    }
    if (!Number.isInteger(targetScale) || targetScale < 0) {
      throw new Error(`Invalid targetScale: ${targetScale}`);
    }

    // We want round((this.unscaled / 10^this.scale) / (o.unscaled / 10^o.scale) * 10^targetScale)
    // = round((this.unscaled * 10^(targetScale + o.scale - this.scale)) / o.unscaled)
    const expDiff = targetScale + o.scale - this.scale;
    let numerator = this.unscaled;
    let denominator = o.unscaled;

    if (expDiff >= 0) {
      numerator *= pow10(expDiff);
    } else {
      denominator *= pow10(-expDiff);
    }

    const rounded = divideWithRounding(numerator, denominator, mode);
    return new Decimal(rounded, targetScale);
  }

  public round(targetScale: number, mode: RoundingMode = 'HALF_EVEN'): Decimal {
    if (!Number.isInteger(targetScale) || targetScale < 0) {
      throw new Error(`Invalid targetScale: ${targetScale}`);
    }
    if (targetScale === this.scale) {
      return this;
    }
    if (targetScale > this.scale) {
      return new Decimal(this.unscaled * pow10(targetScale - this.scale), targetScale);
    }
    const divisor = pow10(this.scale - targetScale);
    const rounded = divideWithRounding(this.unscaled, divisor, mode);
    return new Decimal(rounded, targetScale);
  }

  public abs(): Decimal {
    return this.unscaled < 0n ? new Decimal(-this.unscaled, this.scale) : this;
  }

  public neg(): Decimal {
    return this.unscaled === 0n ? this : new Decimal(-this.unscaled, this.scale);
  }

  public compare(other: Decimal | string | number): -1 | 0 | 1 {
    const o = Decimal.from(other);
    const [a, b] = this.align(o);
    if (a < b) return -1;
    if (a > b) return 1;
    return 0;
  }

  public equals(other: Decimal | string | number): boolean {
    return this.compare(other) === 0;
  }

  public gt(other: Decimal | string | number): boolean {
    return this.compare(other) === 1;
  }

  public gte(other: Decimal | string | number): boolean {
    return this.compare(other) >= 0;
  }

  public lt(other: Decimal | string | number): boolean {
    return this.compare(other) === -1;
  }

  public lte(other: Decimal | string | number): boolean {
    return this.compare(other) <= 0;
  }

  public isZero(): boolean {
    return this.unscaled === 0n;
  }

  public isPositive(): boolean {
    return this.unscaled > 0n;
  }

  public isNegative(): boolean {
    return this.unscaled < 0n;
  }

  /**
   * Exact divisibility check used for tick size and lot size validation.
   */
  public isMultipleOf(step: Decimal | string | number): boolean {
    const s = Decimal.from(step);
    if (s.unscaled <= 0n) {
      throw new Error('Step must be strictly positive');
    }
    const [a, b] = this.align(s);
    return a % b === 0n;
  }

  public toFixed(scale: number, mode: RoundingMode = 'HALF_EVEN'): string {
    const r = this.round(scale, mode);
    return r.toString();
  }

  public toString(): string {
    if (this.scale === 0) {
      return this.unscaled.toString();
    }
    const negative = this.unscaled < 0n;
    const digits = absBigInt(this.unscaled).toString().padStart(this.scale + 1, '0');
    const splitAt = digits.length - this.scale;
    const intPart = digits.slice(0, splitAt);
    const fracPart = digits.slice(splitAt);
    return `${negative ? '-' : ''}${intPart}.${fracPart}`;
  }
}

function divideWithRounding(numerator: bigint, denominator: bigint, mode: RoundingMode): bigint {
  if (denominator === 0n) {
    throw new Error('Division by zero');
  }
  const negative = (numerator < 0n) !== (denominator < 0n);
  const absNum = absBigInt(numerator);
  const absDen = absBigInt(denominator);

  const quotient = absNum / absDen;
  const remainder = absNum % absDen;

  if (remainder === 0n) {
    return negative && quotient !== 0n ? -quotient : quotient;
  }

  let increment = false;
  switch (mode) {
    case 'HALF_UP': {
      increment = remainder * 2n >= absDen;
      break;
    }
    case 'HALF_EVEN': {
      const doubled = remainder * 2n;
      if (doubled > absDen) {
        increment = true;
      } else if (doubled === absDen) {
        increment = quotient % 2n !== 0n;
      }
      break;
    }
    case 'CEIL': {
      increment = !negative;
      break;
    }
    case 'FLOOR': {
      increment = negative;
      break;
    }
  }

  const magnitude = increment ? quotient + 1n : quotient;
  return negative && magnitude !== 0n ? -magnitude : magnitude;
}

/**
 * Converts an exact decimal amount to GBP using configured static/snapshot FX rates
 * with explicit HALF_EVEN rounding.
 */
export function convertToGbp(
  amount: Decimal,
  currency: string,
  fxRatesToGbp: Record<string, string>,
  scale = 2,
  mode: RoundingMode = 'HALF_EVEN',
): Decimal {
  const rateRaw = fxRatesToGbp[currency.toUpperCase()];
  if (!rateRaw) {
    throw new Error(`Missing FX conversion rate to GBP for currency: ${currency}`);
  }
  const rate = Decimal.parse(rateRaw);
  return amount.mul(rate).round(scale, mode);
}
