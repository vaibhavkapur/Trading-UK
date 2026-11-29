/**
 * Exact scaled-integer decimal arithmetic using BigInt.
 *
 * Scales:
 * - QUANTITY_SCALE = 8 (supports Trading 212 fractional shares down to 1e-8)
 * - PRICE_SCALE    = 4 (supports sub-penny / 4-decimal instrument quotes)
 * - MONEY_SCALE    = 2 (standard GBP currency representation)
 *
 * Rounding:
 * - Default rounding mode is HALF_EVEN (banker's rounding) for deterministic,
 *   unbiased monetary and notional calculations.
 */

export const QUANTITY_SCALE = 8;
export const PRICE_SCALE = 4;
export const MONEY_SCALE = 2;

export type RoundingMode = 'HALF_EVEN' | 'HALF_UP' | 'FLOOR' | 'CEIL';

const DECIMAL_PATTERN = /^([+-])?(\d+)(?:\.(\d+))?$/;

export function pow10(exponent: number): bigint {
  if (!Number.isInteger(exponent) || exponent < 0) {
    throw new RangeError(`Exponent must be a non-negative integer, received: ${exponent}`);
  }
  return 10n ** BigInt(exponent);
}

/**
 * Divide numerator by denominator using exact BigInt arithmetic and explicit rounding.
 */
export function divideRounded(
  numerator: bigint,
  denominator: bigint,
  rounding: RoundingMode = 'HALF_EVEN',
): bigint {
  if (denominator === 0n) {
    throw new RangeError('Division by zero in exact decimal arithmetic');
  }

  let num = numerator;
  let den = denominator;
  if (den < 0n) {
    num = -num;
    den = -den;
  }

  const quotient = num / den;
  const remainder = num % den;

  if (remainder === 0n) {
    return quotient;
  }

  const isNegative = num < 0n;
  const absRemainder = isNegative ? -remainder : remainder;
  const twiceRemainder = absRemainder * 2n;

  switch (rounding) {
    case 'FLOOR':
      return isNegative ? quotient - 1n : quotient;
    case 'CEIL':
      return isNegative ? quotient : quotient + 1n;
    case 'HALF_UP':
      if (twiceRemainder >= den) {
        return isNegative ? quotient - 1n : quotient + 1n;
      }
      return quotient;
    case 'HALF_EVEN': {
      if (twiceRemainder > den) {
        return isNegative ? quotient - 1n : quotient + 1n;
      }
      if (twiceRemainder < den) {
        return quotient;
      }
      // Exact tie: round to nearest even integer
      const isOdd = (quotient < 0n ? -quotient : quotient) % 2n === 1n;
      if (!isOdd) {
        return quotient;
      }
      return isNegative ? quotient - 1n : quotient + 1n;
    }
  }
}

export class ScaledDecimal {
  public readonly scaled: bigint;
  public readonly scale: number;

  private constructor(scaled: bigint, scale: number) {
    this.scaled = scaled;
    this.scale = scale;
  }

  public static fromScaled(scaled: bigint, scale: number): ScaledDecimal {
    if (!Number.isInteger(scale) || scale < 0 || scale > 18) {
      throw new RangeError(`Invalid decimal scale: ${scale}`);
    }
    return new ScaledDecimal(scaled, scale);
  }

  public static zero(scale: number): ScaledDecimal {
    return ScaledDecimal.fromScaled(0n, scale);
  }

  public static parse(
    raw: string | number,
    scale: number,
    rounding: RoundingMode = 'HALF_EVEN',
  ): ScaledDecimal {
    const str = typeof raw === 'number' ? raw.toString() : raw.trim();
    if (typeof raw === 'number' && !Number.isFinite(raw)) {
      throw new RangeError(`Non-finite numeric value cannot be parsed as decimal: ${raw}`);
    }
    if (str.includes('e') || str.includes('E')) {
      throw new RangeError(
        `Scientific notation is not accepted for exact financial decimals: "${str}"`,
      );
    }

    const match = DECIMAL_PATTERN.exec(str);
    if (!match) {
      throw new RangeError(`Invalid decimal string: "${str}"`);
    }

    const sign = match[1] === '-' ? -1n : 1n;
    const intPart = match[2] ?? '0';
    const fracPart = match[3] ?? '';

    if (fracPart.length <= scale) {
      const paddedFrac = fracPart.padEnd(scale, '0');
      const combined = BigInt(`${intPart}${paddedFrac}`);
      return ScaledDecimal.fromScaled(sign * combined, scale);
    }

    // Round excess fractional digits deterministically
    const fullDigits = BigInt(`${intPart}${fracPart}`);
    const excessScale = fracPart.length - scale;
    const divisor = pow10(excessScale);
    const rounded = divideRounded(sign * fullDigits, divisor, rounding);
    return ScaledDecimal.fromScaled(rounded, scale);
  }

  public rescale(newScale: number, rounding: RoundingMode = 'HALF_EVEN'): ScaledDecimal {
    if (newScale === this.scale) {
      return this;
    }
    if (newScale > this.scale) {
      const factor = pow10(newScale - this.scale);
      return ScaledDecimal.fromScaled(this.scaled * factor, newScale);
    }
    const divisor = pow10(this.scale - newScale);
    return ScaledDecimal.fromScaled(divideRounded(this.scaled, divisor, rounding), newScale);
  }

  public add(other: ScaledDecimal): ScaledDecimal {
    this.assertSameScale(other);
    return ScaledDecimal.fromScaled(this.scaled + other.scaled, this.scale);
  }

  public sub(other: ScaledDecimal): ScaledDecimal {
    this.assertSameScale(other);
    return ScaledDecimal.fromScaled(this.scaled - other.scaled, this.scale);
  }

  public mul(
    other: ScaledDecimal,
    targetScale: number,
    rounding: RoundingMode = 'HALF_EVEN',
  ): ScaledDecimal {
    const product = this.scaled * other.scaled;
    const combinedScale = this.scale + other.scale;
    if (combinedScale === targetScale) {
      return ScaledDecimal.fromScaled(product, targetScale);
    }
    if (targetScale > combinedScale) {
      return ScaledDecimal.fromScaled(product * pow10(targetScale - combinedScale), targetScale);
    }
    const divisor = pow10(combinedScale - targetScale);
    return ScaledDecimal.fromScaled(divideRounded(product, divisor, rounding), targetScale);
  }

  public div(
    other: ScaledDecimal,
    targetScale: number,
    rounding: RoundingMode = 'HALF_EVEN',
  ): ScaledDecimal {
    if (other.scaled === 0n) {
      throw new RangeError('Division by zero');
    }
    const shift = targetScale + other.scale - this.scale;
    if (shift >= 0) {
      const numerator = this.scaled * pow10(shift);
      return ScaledDecimal.fromScaled(divideRounded(numerator, other.scaled, rounding), targetScale);
    }
    const denominator = other.scaled * pow10(-shift);
    return ScaledDecimal.fromScaled(divideRounded(this.scaled, denominator, rounding), targetScale);
  }

  public compare(other: ScaledDecimal): -1 | 0 | 1 {
    const maxScale = Math.max(this.scale, other.scale);
    const a = this.rescale(maxScale).scaled;
    const b = other.rescale(maxScale).scaled;
    if (a < b) return -1;
    if (a > b) return 1;
    return 0;
  }

  public isZero(): boolean {
    return this.scaled === 0n;
  }

  public isPositive(): boolean {
    return this.scaled > 0n;
  }

  public isNegative(): boolean {
    return this.scaled < 0n;
  }

  public isWholeNumber(): boolean {
    if (this.scale === 0) return true;
    const unit = pow10(this.scale);
    return this.scaled % unit === 0n;
  }

  public toFixedString(): string {
    const negative = this.scaled < 0n;
    const abs = negative ? -this.scaled : this.scaled;
    if (this.scale === 0) {
      return `${negative ? '-' : ''}${abs.toString()}`;
    }
    const unit = pow10(this.scale);
    const intPart = abs / unit;
    const fracPart = (abs % unit).toString().padStart(this.scale, '0');
    return `${negative ? '-' : ''}${intPart.toString()}.${fracPart}`;
  }

  public toString(): string {
    return this.toFixedString();
  }

  private assertSameScale(other: ScaledDecimal): void {
    if (this.scale !== other.scale) {
      throw new RangeError(
        `Decimal scale mismatch: left=${this.scale}, right=${other.scale}. Rescale explicitly.`,
      );
    }
  }
}

/**
 * Convert a minor-unit GBX (pence) price into GBP (pounds) with exact arithmetic.
 * Non-GBX currencies are returned unchanged (caller should handle FX rates explicitly if cross-currency).
 */
export function convertQuotePriceToGbp(
  price: ScaledDecimal,
  currencyCode: string,
  rounding: RoundingMode = 'HALF_EVEN',
): { priceGbp: ScaledDecimal; convertedFrom: string; fxAssumption: string } {
  const upper = currencyCode.toUpperCase();
  if (upper === 'GBP') {
    return {
      priceGbp: price.rescale(PRICE_SCALE, rounding),
      convertedFrom: 'GBP',
      fxAssumption: '1 GBP = 1 GBP (native)',
    };
  }
  if (upper === 'GBX') {
    const hundred = ScaledDecimal.parse('100', PRICE_SCALE);
    return {
      priceGbp: price.div(hundred, PRICE_SCALE, rounding),
      convertedFrom: 'GBX',
      fxAssumption: '100 GBX (pence) = 1 GBP (exact minor-unit conversion)',
    };
  }
  throw new RangeError(
    `Unsupported quote currency "${currencyCode}" for GBP notional conversion without an explicit FX feed.`,
  );
}

/**
 * Calculate exact notional value in GBP (MONEY_SCALE = 2) for quantity * unitPrice.
 */
export function calculateNotionalGbp(
  quantity: ScaledDecimal,
  unitPrice: ScaledDecimal,
  priceCurrencyCode: string,
  rounding: RoundingMode = 'HALF_EVEN',
): { notionalGbp: ScaledDecimal; unitPriceGbp: ScaledDecimal; fxAssumption: string } {
  const { priceGbp, fxAssumption } = convertQuotePriceToGbp(unitPrice, priceCurrencyCode, rounding);
  const notionalGbp = quantity.mul(priceGbp, MONEY_SCALE, rounding);
  return { notionalGbp, unitPriceGbp: priceGbp, fxAssumption };
}
