import { Decimal } from './decimal.js';
import type { Direction, MarketDetails, SizingBreakdown } from './types.js';

export interface SizingInput {
  market: MarketDetails;
  direction: Direction;
  size: string;
  stopDistancePoints: string;
  limitDistancePoints?: string;
}

/**
 * Deterministic CFD and Spread-Bet sizing calculator using exact BigInt Decimal math.
 *
 * Conventions:
 * - Rounding mode: HALF_EVEN (banker's rounding) for all monetary outputs (2 decimal places).
 * - Reference entry price: offer for BUY, bid for SELL.
 * - Risk per point (GBP): size * valueOfOnePip.
 *   - Spread Bet (£1/pt): valueOfOnePip = 1 -> size 2.5 = £2.50/pt.
 *   - FTSE CFD (£10/pt per lot): valueOfOnePip = 10 -> size 0.5 = £5.00/pt.
 * - Max loss to stop (GBP): stopDistancePoints * riskPerPoint.
 * - Notional exposure (GBP): size * contractSize * referenceEntryPrice.
 * - Required margin (GBP): notionalExposure * marginFactor.
 */
export function calculateDeterministicSizing(input: SizingInput): SizingBreakdown | null {
  const { market, direction } = input;
  const entryRaw = direction === 'BUY' ? market.offer : market.bid;
  if (!entryRaw) {
    return null;
  }

  const entry = Decimal.parse(entryRaw);
  const size = Decimal.parse(input.size);
  const stopDist = Decimal.parse(input.stopDistancePoints);
  const limitDist = input.limitDistancePoints ? Decimal.parse(input.limitDistancePoints) : null;
  const contractSize = Decimal.parse(market.contractSize);
  const valueOfOnePip = Decimal.parse(market.valueOfOnePip);
  const marginFactor = Decimal.parse(market.marginFactor);

  if (!size.isPositive() || !stopDist.isPositive()) {
    return null;
  }

  const stopLevel = direction === 'BUY' ? entry.sub(stopDist) : entry.add(stopDist);
  const limitLevel = limitDist
    ? direction === 'BUY'
      ? entry.add(limitDist)
      : entry.sub(limitDist)
    : null;

  const riskPerPoint = size.mul(valueOfOnePip, 'HALF_EVEN');
  const maxLoss = stopDist.mul(riskPerPoint, 'HALF_EVEN');
  const notionalExposure = size.mul(contractSize, 'HALF_EVEN').mul(entry, 'HALF_EVEN');
  const requiredMargin = notionalExposure.mul(marginFactor, 'HALF_EVEN');
  const rewardToRisk = limitDist ? limitDist.div(stopDist, 'HALF_EVEN') : null;

  return {
    productType: market.productType,
    currency: market.currencyCode,
    referenceEntryPrice: entry.toString(),
    stopLevel: stopLevel.toString(),
    limitLevel: limitLevel ? limitLevel.toString() : null,
    stopDistancePoints: stopDist.toString(),
    limitDistancePoints: limitDist ? limitDist.toString() : null,
    size: size.toString(),
    contractSize: contractSize.toString(),
    valueOfOnePip: valueOfOnePip.toString(),
    riskPerPointGbp: riskPerPoint.toFixed(2, 'HALF_EVEN'),
    maxLossGbp: maxLoss.toFixed(2, 'HALF_EVEN'),
    notionalExposureGbp: notionalExposure.toFixed(2, 'HALF_EVEN'),
    requiredMarginGbp: requiredMargin.toFixed(2, 'HALF_EVEN'),
    rewardToRiskRatio: rewardToRisk ? rewardToRisk.toFixed(2, 'HALF_EVEN') : null,
    roundingMode: 'HALF_EVEN',
  };
}
