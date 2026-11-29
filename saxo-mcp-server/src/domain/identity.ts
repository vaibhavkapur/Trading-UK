import { Decimal } from './decimal.js';
import { InstrumentIdentityError, RiskLimitExceededError } from './errors.js';
import type { AssetType, Instrument } from './types.js';

/**
 * Validates that a (uic, assetType) pair refers to a valid instrument and that
 * the requested assetType matches the instrument's canonical Saxo AssetType.
 */
export function validateInstrumentIdentity(
  instruments: readonly Instrument[],
  uic: number,
  assetType: AssetType,
): Instrument {
  if (!Number.isInteger(uic) || uic <= 0) {
    throw new InstrumentIdentityError(
      'INVALID_UIC',
      `UIC must be a positive integer, received ${String(uic)}`,
      { details: { uic, assetType } },
    );
  }

  const matchingByUic = instruments.filter((inst) => inst.uic === uic);
  if (matchingByUic.length === 0) {
    throw new InstrumentIdentityError(
      'UIC_NOT_FOUND',
      `Instrument with UIC ${uic} was not found in the SIM catalog.`,
      { details: { uic, assetType } },
    );
  }

  const exactMatch = matchingByUic.find((inst) => inst.assetType === assetType);
  if (!exactMatch) {
    const validAssetTypes = matchingByUic.map((inst) => inst.assetType);
    throw new InstrumentIdentityError(
      'UIC_ASSET_TYPE_MISMATCH',
      `UIC ${uic} does not match AssetType "${assetType}". Expected one of: ${validAssetTypes.join(', ')}.`,
      {
        details: {
          uic,
          requestedAssetType: assetType,
          validAssetTypes,
        },
      },
    );
  }

  return exactMatch;
}

/**
 * Validates exact quantity lot-size increments and optional price tick-size increments
 * using scaled-integer Decimal arithmetic (never binary floating point).
 */
export function validateOrderIncrements(
  instrument: Instrument,
  amountStr: string,
  limitPriceStr?: string,
): void {
  const amount = Decimal.parse(amountStr);
  if (!amount.isPositive()) {
    throw new RiskLimitExceededError(
      'INVALID_QUANTITY',
      `Order quantity must be strictly positive, received ${amountStr}.`,
      { details: { uic: instrument.uic, assetType: instrument.assetType, amount: amountStr } },
    );
  }

  const lotSize = Decimal.parse(instrument.lotSize);
  if (!amount.isMultipleOf(lotSize)) {
    throw new RiskLimitExceededError(
      'INVALID_LOT_SIZE',
      `Order quantity ${amountStr} is not a multiple of lot size ${instrument.lotSize} for ${instrument.symbol}.`,
      {
        details: {
          uic: instrument.uic,
          assetType: instrument.assetType,
          symbol: instrument.symbol,
          amount: amountStr,
          lotSize: instrument.lotSize,
        },
      },
    );
  }

  if (limitPriceStr !== undefined) {
    const price = Decimal.parse(limitPriceStr);
    if (!price.isPositive()) {
      throw new RiskLimitExceededError(
        'INVALID_PRICE',
        `Limit price must be strictly positive, received ${limitPriceStr}.`,
        { details: { uic: instrument.uic, assetType: instrument.assetType, limitPrice: limitPriceStr } },
      );
    }

    const tickSize = Decimal.parse(instrument.tickSize);
    if (!price.isMultipleOf(tickSize)) {
      throw new RiskLimitExceededError(
        'INVALID_TICK_SIZE',
        `Limit price ${limitPriceStr} is not aligned with tick size ${instrument.tickSize} for ${instrument.symbol}.`,
        {
          details: {
            uic: instrument.uic,
            assetType: instrument.assetType,
            symbol: instrument.symbol,
            limitPrice: limitPriceStr,
            tickSize: instrument.tickSize,
          },
        },
      );
    }
  }
}
