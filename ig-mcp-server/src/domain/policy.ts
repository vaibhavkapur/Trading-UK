import type { AppConfig } from '../config/loader.js';
import { Decimal } from './decimal.js';
import type {
  DemoProposalRequest,
  MarketDetails,
  PolicyCheckResult,
  PositionsSnapshot,
  SizingBreakdown,
} from './types.js';

export interface PolicyEvaluationContext {
  config: AppConfig;
  request: DemoProposalRequest;
  market: MarketDetails;
  positions: PositionsSnapshot;
  sizing: SizingBreakdown | null;
}

export interface PolicyEvaluationOutcome {
  passed: boolean;
  checks: PolicyCheckResult[];
}

export function evaluateProposalPolicy(ctx: PolicyEvaluationContext): PolicyEvaluationOutcome {
  const { config, request, market, positions, sizing } = ctx;
  const policy = config.riskPolicy;
  const checks: PolicyCheckResult[] = [];

  // 1. Explicit Demo / Paper intent only
  const intentValid = request.intent === 'DEMO' || request.intent === 'PAPER';
  checks.push({
    ruleId: 'INTENT_DEMO_ONLY',
    passed: intentValid,
    severity: 'BLOCK',
    message: intentValid
      ? `Explicit ${request.intent} intent accepted (live trading disabled).`
      : `Rejected non-demo execution intent "${String(request.intent)}".`,
    measured: String(request.intent),
    limit: 'DEMO | PAPER',
  });

  // 2. Market status must be TRADEABLE
  const marketOpen = market.marketStatus === 'TRADEABLE';
  checks.push({
    ruleId: 'MARKET_TRADEABLE',
    passed: marketOpen,
    severity: 'BLOCK',
    message: marketOpen
      ? `Market ${market.epic} status is TRADEABLE.`
      : `Market ${market.epic} is not tradeable (status: ${market.marketStatus}).`,
    measured: market.marketStatus,
    limit: 'TRADEABLE',
  });

  // 3. Valid two-way quote present
  let quoteValid = false;
  if (market.bid !== null && market.offer !== null) {
    const bidDec = Decimal.parse(market.bid);
    const offerDec = Decimal.parse(market.offer);
    quoteValid = bidDec.isPositive() && offerDec.gte(bidDec);
  }
  checks.push({
    ruleId: 'QUOTE_PRICES_PRESENT',
    passed: quoteValid,
    severity: 'BLOCK',
    message: quoteValid
      ? `Two-way quote present (bid ${market.bid}, offer ${market.offer}).`
      : `Missing or crossed quote for ${market.epic} (bid=${String(market.bid)}, offer=${String(market.offer)}).`,
  });

  // 4. Quote freshness check
  const freshOk =
    market.freshness.state === 'FRESH' || market.freshness.state === 'STALE_WARNING';
  checks.push({
    ruleId: 'QUOTE_FRESHNESS',
    passed: freshOk,
    severity: 'BLOCK',
    message: freshOk
      ? `Quote freshness ${market.freshness.state} (${market.freshness.quoteAgeMs}ms <= ${market.freshness.maxQuoteAgeMs}ms).`
      : `Quote rejected due to freshness state ${market.freshness.state} (age=${String(market.freshness.quoteAgeMs)}ms, max=${market.freshness.maxQuoteAgeMs}ms).`,
    measured: market.freshness.quoteAgeMs !== null ? `${market.freshness.quoteAgeMs}ms` : 'MISSING',
    limit: `${market.freshness.maxQuoteAgeMs}ms`,
  });

  // 5. Deal size bounds & step increment
  let sizeDec: Decimal | null = null;
  try {
    sizeDec = Decimal.parse(request.size);
  } catch {
    sizeDec = null;
  }

  const minDealSize = Decimal.parse(market.dealingRules.minDealSize);
  const maxBrokerSize = Decimal.parse(market.dealingRules.maxDealSize);
  const maxPolicySize = Decimal.parse(policy.maxPositionSize);
  const effectiveMaxSize = maxBrokerSize.lt(maxPolicySize) ? maxBrokerSize : maxPolicySize;
  const sizeStep = Decimal.parse(market.dealingRules.sizeStepIncrement);

  const sizeInRange =
    sizeDec !== null && sizeDec.isPositive() && sizeDec.gte(minDealSize) && sizeDec.lte(effectiveMaxSize);
  checks.push({
    ruleId: 'SIZE_BOUNDS',
    passed: sizeInRange,
    severity: 'BLOCK',
    message: sizeInRange
      ? `Size ${request.size} is within [${minDealSize.toString()}, ${effectiveMaxSize.toString()}].`
      : `Size ${request.size} is outside permitted range [${minDealSize.toString()}, ${effectiveMaxSize.toString()}].`,
    measured: request.size,
    limit: `[${minDealSize.toString()}, ${effectiveMaxSize.toString()}]`,
  });

  const stepAligned = sizeDec !== null && sizeDec.isPositive() && sizeDec.isMultipleOf(sizeStep);
  checks.push({
    ruleId: 'SIZE_STEP_INCREMENT',
    passed: stepAligned,
    severity: 'BLOCK',
    message: stepAligned
      ? `Size ${request.size} aligns with step increment ${sizeStep.toString()}.`
      : `Size ${request.size} does not align with step increment ${sizeStep.toString()}.`,
    measured: request.size,
    limit: `multiple of ${sizeStep.toString()}`,
  });

  // 6. Guaranteed stop policy
  const guaranteedStop = Boolean(request.guaranteedStop);
  const guaranteedAllowed = !guaranteedStop || policy.allowGuaranteedStop;
  checks.push({
    ruleId: 'GUARANTEED_STOP_POLICY',
    passed: guaranteedAllowed,
    severity: 'BLOCK',
    message: guaranteedAllowed
      ? guaranteedStop
        ? 'Guaranteed (controlled risk) stop enabled and permitted.'
        : 'Standard stop loss selected.'
      : 'Guaranteed stops are disabled by current risk policy.',
  });

  // 7. Stop distance bounds
  let stopDistDec: Decimal | null = null;
  try {
    stopDistDec = Decimal.parse(request.stopDistancePoints);
  } catch {
    stopDistDec = null;
  }

  const brokerMinStop = Decimal.parse(
    guaranteedStop
      ? market.dealingRules.minControlledRiskStopDistance
      : market.dealingRules.minNormalStopOrLimitDistance,
  );
  const stopBuffer = Decimal.parse(policy.minStopDistanceBufferPoints);
  const effectiveMinStop = brokerMinStop.add(stopBuffer);
  const brokerMaxStop = Decimal.parse(market.dealingRules.maxStopOrLimitDistance);

  const stopProvided = stopDistDec !== null && stopDistDec.isPositive();
  checks.push({
    ruleId: 'STOP_LOSS_REQUIRED',
    passed: !policy.requireStopLoss || stopProvided,
    severity: 'BLOCK',
    message: stopProvided
      ? `Mandatory stop distance provided (${request.stopDistancePoints} pts).`
      : 'Positive stopDistancePoints is mandatory under risk policy.',
    measured: request.stopDistancePoints,
    limit: '> 0',
  });

  const stopInBounds =
    stopDistDec !== null &&
    stopDistDec.gte(effectiveMinStop) &&
    stopDistDec.lte(brokerMaxStop);
  checks.push({
    ruleId: 'STOP_DISTANCE_BOUNDS',
    passed: stopInBounds,
    severity: 'BLOCK',
    message: stopInBounds
      ? `Stop distance ${request.stopDistancePoints} pts is within [${effectiveMinStop.toString()}, ${brokerMaxStop.toString()}] pts.`
      : `Stop distance ${request.stopDistancePoints} pts violates bounds [${effectiveMinStop.toString()}, ${brokerMaxStop.toString()}] pts.`,
    measured: `${request.stopDistancePoints} pts`,
    limit: `[${effectiveMinStop.toString()}, ${brokerMaxStop.toString()}] pts`,
  });

  // 8. Risk, exposure, and margin limits (requires valid sizing)
  if (!sizing) {
    checks.push({
      ruleId: 'SIZING_COMPUTABLE',
      passed: false,
      severity: 'BLOCK',
      message: 'Deterministic sizing could not be computed due to missing quote or invalid inputs.',
    });
  } else {
    const maxLoss = Decimal.parse(sizing.maxLossGbp);
    const maxRiskLimit = Decimal.parse(policy.maxRiskPerTradeGbp);
    const riskOk = maxLoss.lte(maxRiskLimit);
    checks.push({
      ruleId: 'MAX_RISK_PER_TRADE',
      passed: riskOk,
      severity: 'BLOCK',
      message: riskOk
        ? `Estimated stop loss £${maxLoss.toFixed(2)} is within single-trade cap £${maxRiskLimit.toFixed(2)}.`
        : `Estimated stop loss £${maxLoss.toFixed(2)} exceeds single-trade cap £${maxRiskLimit.toFixed(2)}.`,
      measured: `£${maxLoss.toFixed(2)}`,
      limit: `£${maxRiskLimit.toFixed(2)}`,
    });

    const newNotional = Decimal.parse(sizing.notionalExposureGbp);
    const singleExpCap = Decimal.parse(policy.maxSinglePositionExposureGbp);
    const singleExpOk = newNotional.lte(singleExpCap);
    checks.push({
      ruleId: 'MAX_SINGLE_POSITION_EXPOSURE',
      passed: singleExpOk,
      severity: 'BLOCK',
      message: singleExpOk
        ? `Single-position notional £${newNotional.toFixed(2)} is within cap £${singleExpCap.toFixed(2)}.`
        : `Single-position notional £${newNotional.toFixed(2)} exceeds cap £${singleExpCap.toFixed(2)}.`,
      measured: `£${newNotional.toFixed(2)}`,
      limit: `£${singleExpCap.toFixed(2)}`,
    });

    const existingGross = Decimal.parse(positions.aggregate.grossExposureGbp);
    const projectedGross = existingGross.add(newNotional);
    const totalExpCap = Decimal.parse(policy.maxTotalExposureGbp);
    const totalExpOk = projectedGross.lte(totalExpCap);
    checks.push({
      ruleId: 'MAX_TOTAL_EXPOSURE',
      passed: totalExpOk,
      severity: 'BLOCK',
      message: totalExpOk
        ? `Projected gross exposure £${projectedGross.toFixed(2)} is within cap £${totalExpCap.toFixed(2)}.`
        : `Projected gross exposure £${projectedGross.toFixed(2)} exceeds cap £${totalExpCap.toFixed(2)}.`,
      measured: `£${projectedGross.toFixed(2)}`,
      limit: `£${totalExpCap.toFixed(2)}`,
    });

    const requiredMargin = Decimal.parse(sizing.requiredMarginGbp);
    const availableFunds = Decimal.parse(positions.account.available);
    const marginAvailableOk = requiredMargin.lte(availableFunds);
    checks.push({
      ruleId: 'MARGIN_AVAILABLE',
      passed: marginAvailableOk,
      severity: 'BLOCK',
      message: marginAvailableOk
        ? `Required margin £${requiredMargin.toFixed(2)} fits within available funds £${availableFunds.toFixed(2)}.`
        : `Required margin £${requiredMargin.toFixed(2)} exceeds available funds £${availableFunds.toFixed(2)}.`,
      measured: `£${requiredMargin.toFixed(2)}`,
      limit: `£${availableFunds.toFixed(2)}`,
    });

    const balance = Decimal.parse(positions.account.balance);
    const unrealizedPnl = Decimal.parse(positions.aggregate.totalUnrealizedPnlGbp);
    const equity = balance.add(unrealizedPnl);
    const projectedMargin = Decimal.parse(positions.aggregate.totalMarginUsedGbp).add(requiredMargin);
    const projectedUtilPct = equity.isPositive()
      ? projectedMargin.div(equity).mul(Decimal.parse('100'))
      : Decimal.parse('100');
    const maxUtilPct = Decimal.parse(policy.maxMarginUtilizationPct);
    const utilOk = projectedUtilPct.lte(maxUtilPct);
    checks.push({
      ruleId: 'MAX_MARGIN_UTILIZATION',
      passed: utilOk,
      severity: 'BLOCK',
      message: utilOk
        ? `Projected margin utilization ${projectedUtilPct.toFixed(2)}% is within cap ${maxUtilPct.toFixed(2)}%.`
        : `Projected margin utilization ${projectedUtilPct.toFixed(2)}% exceeds cap ${maxUtilPct.toFixed(2)}%.`,
      measured: `${projectedUtilPct.toFixed(2)}%`,
      limit: `${maxUtilPct.toFixed(2)}%`,
    });
  }

  const passed = checks.every((c) => c.severity !== 'BLOCK' || c.passed);
  return { passed, checks };
}
