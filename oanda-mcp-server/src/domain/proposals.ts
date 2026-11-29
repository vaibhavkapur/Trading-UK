import { randomUUID } from 'node:crypto';
import type { AuditLogger } from './audit.js';
import { Decimal } from './decimal.js';
import { computeExposureReport } from './exposure.js';
import { calculateFxRisk, validateOrderUnits, validatePricePrecision } from './fx-calculator.js';
import { evaluateFxMarketStatus } from './market-hours.js';
import type { QuoteCache } from './quote-cache.js';
import type { ReconciliationService } from './reconciliation.js';
import { computeProposalHash, type HumanApprovalAuthority } from './security.js';
import type { BrokerTransport } from '../transport/types.js';
import {
  DomainError,
  type Clock,
  type HumanApprovalProof,
  type InstrumentSpec,
  type OrderSide,
  type PracticeOrderIntent,
  type PracticeProposal,
  type PreTradeCheckResult,
  type PriceQuote,
  type ProposalOrderType,
  type ProposalSubmissionResult,
  type ServerConfig,
} from './types.js';

export interface CreateProposalInput {
  intent: PracticeOrderIntent;
  instrument: string;
  side: OrderSide;
  units: string;
  orderType: ProposalOrderType;
  limitPrice?: string;
  stopLossPrice?: string;
  takeProfitPrice?: string;
  rationale?: string;
}

export class PracticeProposalService {
  private readonly proposals = new Map<string, PracticeProposal>();
  private readonly config: ServerConfig;
  private readonly transport: BrokerTransport;
  private readonly quoteCache: QuoteCache;
  private readonly reconciliation: ReconciliationService;
  private readonly approvalAuthority: HumanApprovalAuthority;
  private readonly audit: AuditLogger;
  private readonly clock: Clock;

  constructor(params: {
    config: ServerConfig;
    transport: BrokerTransport;
    quoteCache: QuoteCache;
    reconciliation: ReconciliationService;
    approvalAuthority: HumanApprovalAuthority;
    audit: AuditLogger;
    clock?: Clock;
  }) {
    this.config = params.config;
    this.transport = params.transport;
    this.quoteCache = params.quoteCache;
    this.reconciliation = params.reconciliation;
    this.approvalAuthority = params.approvalAuthority;
    this.audit = params.audit;
    this.clock = params.clock ?? (() => new Date());
  }

  getProposal(proposalId: string): PracticeProposal | undefined {
    return this.proposals.get(proposalId);
  }

  listProposals(): PracticeProposal[] {
    return [...this.proposals.values()];
  }

  private async loadMarketContext(): Promise<{
    instrumentsByName: Map<string, InstrumentSpec>;
    quotesByInstrument: Map<string, PriceQuote>;
  }> {
    const [instruments, quotes] = await Promise.all([
      this.transport.listInstruments(),
      this.transport.getPrices(),
    ]);
    const instrumentsByName = new Map(instruments.map((i) => [i.name, i]));
    const quotesByInstrument = new Map(quotes.map((q) => [q.instrument, q]));
    this.quoteCache.putMany(quotes);
    return { instrumentsByName, quotesByInstrument };
  }

  async createProposal(
    input: CreateProposalInput,
    correlationId: string,
  ): Promise<PracticeProposal> {
    if (input.intent !== 'PRACTICE_DEMO') {
      this.audit.record(correlationId, 'proposal.create', 'REJECTED', {
        reason: 'INVALID_INTENT',
        intent: input.intent,
      });
      throw new DomainError(
        'INVALID_INTENT',
        'Only explicit PRACTICE_DEMO intent is permitted; live order intents are forbidden',
        { intent: input.intent },
      );
    }

    const now = this.clock();
    const { instrumentsByName, quotesByInstrument } = await this.loadMarketContext();

    const spec = instrumentsByName.get(input.instrument);
    if (!spec) {
      throw new DomainError('INSTRUMENT_NOT_FOUND', `Unknown instrument "${input.instrument}"`, {
        instrument: input.instrument,
      });
    }

    const quote = quotesByInstrument.get(spec.name);
    if (!quote) {
      throw new DomainError('STALE_QUOTE', `No price snapshot available for ${spec.name}`, {
        instrument: spec.name,
      });
    }

    // 1. Validate market open status
    const marketStatus = evaluateFxMarketStatus(now, quote);
    if (!marketStatus.marketOpen) {
      this.audit.record(correlationId, 'proposal.create', 'REJECTED', {
        reason: 'MARKET_CLOSED',
        instrument: spec.name,
        session: marketStatus.session,
      });
      throw new DomainError('MARKET_CLOSED', marketStatus.reason, {
        instrument: spec.name,
        session: marketStatus.session,
        utcTimestamp: marketStatus.utcTimestamp,
      });
    }

    // 2. Enforce quote freshness
    this.quoteCache.assertFresh(quote);

    // 3. Validate unit sign, precision, and bounds
    const validatedUnits = validateOrderUnits(input.units, input.side, spec);

    // 4. Validate optional limit / stop-loss / take-profit precision
    let validatedLimitPrice: string | undefined;
    if (input.orderType === 'LIMIT') {
      if (!input.limitPrice) {
        throw new DomainError(
          'INVALID_PRICE_PRECISION',
          'LIMIT practice proposal requires an explicit limitPrice',
          { instrument: spec.name },
        );
      }
      validatedLimitPrice = validatePricePrecision(input.limitPrice, spec, 'limitPrice').toFixed(
        spec.displayPrecision,
        'HALF_EVEN',
      );
    }

    let validatedTakeProfit: string | undefined;
    if (input.takeProfitPrice !== undefined) {
      const tp = validatePricePrecision(input.takeProfitPrice, spec, 'takeProfitPrice');
      const refPrice = Decimal.parse(
        validatedLimitPrice ?? (input.side === 'BUY' ? quote.ask : quote.bid),
      );
      if (input.side === 'BUY' && tp.lte(refPrice)) {
        throw new DomainError(
          'INVALID_PRICE_PRECISION',
          `BUY takeProfitPrice (${tp.toString()}) must be above entry price (${refPrice.toString()})`,
        );
      }
      if (input.side === 'SELL' && tp.gte(refPrice)) {
        throw new DomainError(
          'INVALID_PRICE_PRECISION',
          `SELL takeProfitPrice (${tp.toString()}) must be below entry price (${refPrice.toString()})`,
        );
      }
      validatedTakeProfit = tp.toFixed(spec.displayPrecision, 'HALF_EVEN');
    }

    // 5. Compute pre-trade and simulated post-trade exposure & margin
    const account = await this.transport.getAccountSnapshot();
    const preExposure = computeExposureReport(
      account,
      instrumentsByName,
      quotesByInstrument,
      now.toISOString(),
    );

    const nav = Decimal.parse(preExposure.reconciliation.navAccountCcy);
    const riskSummary = calculateFxRisk({
      instrument: spec,
      side: input.side,
      units: validatedUnits.formattedSigned,
      quote,
      quotesByInstrument,
      accountCurrency: this.config.accountCurrency,
      accountNavAccountCcy: nav,
      entryPriceOverride: validatedLimitPrice,
      stopLossPrice: input.stopLossPrice,
    });

    const simulatedAccount = {
      ...account,
      positions: [
        ...account.positions,
        {
          instrument: spec.name,
          units: validatedUnits.formattedSigned,
          averagePrice: riskSummary.entryPrice,
          openedAt: now.toISOString(),
          tradeId: 'SIMULATED',
        },
      ],
    };

    const postExposure = computeExposureReport(
      simulatedAccount,
      instrumentsByName,
      quotesByInstrument,
      now.toISOString(),
    );

    // 6. Enforce configured risk caps
    const limits = this.config.riskLimits;
    const checks: PreTradeCheckResult[] = [];

    const orderNotional = Decimal.parse(riskSummary.notionalAccountCcy);
    const maxOrderNotional = Decimal.parse(limits.maxSingleOrderNotionalGbp);
    checks.push({
      name: 'single_order_notional_cap',
      passed: orderNotional.lte(maxOrderNotional),
      observed: `${orderNotional.toFixed(2)} ${this.config.accountCurrency}`,
      limit: `${maxOrderNotional.toFixed(2)} ${this.config.accountCurrency}`,
      detail: 'Single practice order notional in account currency',
    });

    const postGrossExposure = Decimal.parse(
      postExposure.reconciliation.grossPositionNotionalAccountCcy,
    );
    const maxGrossExposure = Decimal.parse(limits.maxGrossExposureGbp);
    checks.push({
      name: 'post_trade_gross_exposure_cap',
      passed: postGrossExposure.lte(maxGrossExposure),
      observed: `${postGrossExposure.toFixed(2)} ${this.config.accountCurrency}`,
      limit: `${maxGrossExposure.toFixed(2)} ${this.config.accountCurrency}`,
      detail: 'Total post-trade gross position notional',
    });

    const maxNetCcyLimit = Decimal.parse(limits.maxNetCurrencyExposureGbp);
    let largestNetCcyAbs = Decimal.ZERO;
    let largestNetCcyCode = this.config.accountCurrency;
    for (const ccyExp of postExposure.currencyExposures) {
      const absEq = Decimal.parse(ccyExp.netAccountCcyEquivalent).abs();
      if (absEq.gt(largestNetCcyAbs)) {
        largestNetCcyAbs = absEq;
        largestNetCcyCode = ccyExp.currency;
      }
    }
    checks.push({
      name: 'post_trade_net_currency_cap',
      passed: largestNetCcyAbs.lte(maxNetCcyLimit),
      observed: `${largestNetCcyAbs.toFixed(2)} ${this.config.accountCurrency} (${largestNetCcyCode})`,
      limit: `${maxNetCcyLimit.toFixed(2)} ${this.config.accountCurrency}`,
      detail: 'Largest single-currency post-trade net exposure',
    });

    const postMarginUtil = Decimal.parse(postExposure.reconciliation.marginUtilizationPct);
    const maxMarginUtil = Decimal.parse(limits.maxMarginUtilizationPct);
    checks.push({
      name: 'post_trade_margin_utilization_cap',
      passed: postMarginUtil.lte(maxMarginUtil),
      observed: `${postMarginUtil.toFixed(2)}%`,
      limit: `${maxMarginUtil.toFixed(2)}%`,
      detail: 'Post-trade margin used as % of NAV',
    });

    const spreadPips = Decimal.parse(quote.spreadPips);
    const maxSpreadPips = Decimal.parse(limits.maxSpreadPips);
    checks.push({
      name: 'max_spread_guard',
      passed: spreadPips.lte(maxSpreadPips),
      observed: `${spreadPips.toFixed(1)} pips`,
      limit: `${maxSpreadPips.toFixed(1)} pips`,
      detail: 'Bid/ask spread guard against illiquid prints',
    });

    if (riskSummary.riskPctOfNav !== undefined) {
      const riskPct = Decimal.parse(riskSummary.riskPctOfNav);
      const maxRiskPct = Decimal.parse(limits.maxRiskPerTradePct);
      checks.push({
        name: 'max_risk_per_trade_pct',
        passed: riskPct.lte(maxRiskPct),
        observed: `${riskPct.toFixed(2)}%`,
        limit: `${maxRiskPct.toFixed(2)}%`,
        detail: 'Stop-loss risk as % of NAV',
      });
    }

    const failedChecks = checks.filter((c) => !c.passed);
    if (failedChecks.length > 0) {
      this.audit.record(correlationId, 'proposal.create', 'REJECTED', {
        reason: 'RISK_LIMIT_EXCEEDED',
        instrument: spec.name,
        units: validatedUnits.formattedSigned,
        failedChecks,
      });
      throw new DomainError(
        'RISK_LIMIT_EXCEEDED',
        `Practice proposal rejected by pre-trade risk controls: ${failedChecks
          .map((c) => `${c.name} (${c.observed} > ${c.limit})`)
          .join('; ')}`,
        { failedChecks, checks, riskSummary },
      );
    }

    const proposalId = `prop-${randomUUID().slice(0, 12)}`;
    const clientOrderId = `prac-${randomUUID().slice(0, 12)}`;
    const createdAt = now.toISOString();
    const expiresAt = new Date(now.getTime() + this.config.proposalTtlMs).toISOString();

    const baseProposal = {
      proposalId,
      correlationId,
      clientOrderId,
      configVersion: this.config.configVersion,
      environment: 'practice' as const,
      intent: input.intent,
      accountId: account.accountId,
      instrument: spec.name,
      side: input.side,
      units: validatedUnits.formattedSigned,
      orderType: input.orderType,
      referencePrice: riskSummary.entryPrice,
      limitPrice: validatedLimitPrice,
      stopLossPrice: riskSummary.stopLossPrice,
      takeProfitPrice: validatedTakeProfit,
      createdAt,
      expiresAt,
      status: 'PENDING_HUMAN_APPROVAL' as const,
      riskSummary,
      preTradeExposureGbp: preExposure.reconciliation.grossPositionNotionalAccountCcy,
      postTradeExposureGbp: postExposure.reconciliation.grossPositionNotionalAccountCcy,
      preTradeMarginUtilizationPct: preExposure.reconciliation.marginUtilizationPct,
      postTradeMarginUtilizationPct: postExposure.reconciliation.marginUtilizationPct,
      checks,
      approvalInstructions:
        'Human operator must inspect proposalHash, exposure, and margin impact, then sign an out-of-band HUMAN_OPERATOR approval proof before expiresAt. Model-controlled approval is disabled.',
    };

    const proposal: PracticeProposal = {
      ...baseProposal,
      proposalHash: computeProposalHash(baseProposal),
    };

    this.proposals.set(proposalId, proposal);
    this.audit.record(correlationId, 'proposal.created', 'OK', {
      proposalId,
      clientOrderId,
      instrument: spec.name,
      side: input.side,
      units: validatedUnits.formattedSigned,
      notionalAccountCcy: riskSummary.notionalAccountCcy,
      expiresAt,
      proposalHash: proposal.proposalHash,
    });

    return proposal;
  }

  async submitProposal(
    proposalId: string,
    approvalProof: HumanApprovalProof | undefined,
    correlationId: string,
  ): Promise<ProposalSubmissionResult> {
    const proposal = this.proposals.get(proposalId);
    if (!proposal) {
      throw new DomainError('PROPOSAL_NOT_FOUND', `Proposal "${proposalId}" was not found`, {
        proposalId,
      });
    }

    const now = this.clock();

    // 1. Strictly verify out-of-band human approval (rejects model approval, tampering, expiry)
    try {
      this.approvalAuthority.verifyHumanApproval(proposal, approvalProof, now);
    } catch (err) {
      if (err instanceof DomainError && err.code === 'APPROVAL_EXPIRED') {
        proposal.status = 'EXPIRED';
      }
      this.audit.record(correlationId, 'proposal.submit', 'REJECTED', {
        proposalId,
        code: err instanceof DomainError ? err.code : 'APPROVAL_ERROR',
        approverType: approvalProof?.approverType ?? 'NONE',
      });
      throw err;
    }

    // 2. Check idempotency / previous ambiguous state: NEVER blind-retry!
    const { instrumentsByName, quotesByInstrument } = await this.loadMarketContext();

    if (proposal.status === 'FILLED' && proposal.filledTransactionId) {
      const account = await this.transport.getAccountSnapshot();
      const postExposure = computeExposureReport(
        account,
        instrumentsByName,
        quotesByInstrument,
        now.toISOString(),
      );
      return {
        proposalId: proposal.proposalId,
        correlationId,
        clientOrderId: proposal.clientOrderId,
        status: 'RECONCILED_ALREADY_FILLED',
        transactionId: proposal.filledTransactionId,
        fillPrice: proposal.fillPrice ?? proposal.referencePrice,
        units: proposal.units,
        reconciled: true,
        postSubmissionExposure: postExposure,
      };
    }

    // Reconcile against broker transactions first if previously ambiguous OR proactively check clientOrderId
    const existingTx = await this.reconciliation.findOrderByClientOrderId(proposal.clientOrderId);
    if (existingTx) {
      proposal.status = 'FILLED';
      proposal.filledTransactionId = existingTx.id;
      proposal.fillPrice = existingTx.price ?? proposal.referencePrice;

      const reconciled = await this.reconciliation.fullReconcile(
        correlationId,
        instrumentsByName,
        quotesByInstrument,
      );

      this.audit.record(correlationId, 'proposal.reconciled_existing_fill', 'OK', {
        proposalId,
        clientOrderId: proposal.clientOrderId,
        transactionId: existingTx.id,
      });

      return {
        proposalId: proposal.proposalId,
        correlationId,
        clientOrderId: proposal.clientOrderId,
        status: 'RECONCILED_ALREADY_FILLED',
        transactionId: existingTx.id,
        fillPrice: proposal.fillPrice,
        units: proposal.units,
        reconciled: reconciled.exposure.reconciliation.reconciled,
        postSubmissionExposure: reconciled.exposure,
      };
    }

    if (proposal.status === 'SUBMITTED_AMBIGUOUS') {
      this.audit.record(correlationId, 'proposal.submit', 'REJECTED', {
        proposalId,
        reason: 'AMBIGUOUS_SUBMISSION_REQUIRES_RECONCILIATION',
      });
      throw new DomainError(
        'AMBIGUOUS_SUBMISSION_REQUIRES_RECONCILIATION',
        `Proposal "${proposalId}" is in SUBMITTED_AMBIGUOUS state; blind retry is forbidden until transaction reconciliation confirms order fate`,
        { proposalId, clientOrderId: proposal.clientOrderId },
      );
    }

    // 3. Re-check market open and fresh quote right before submission
    const quote = quotesByInstrument.get(proposal.instrument);
    if (!quote) {
      throw new DomainError('STALE_QUOTE', `Missing quote for ${proposal.instrument}`);
    }
    const marketStatus = evaluateFxMarketStatus(now, quote);
    if (!marketStatus.marketOpen) {
      throw new DomainError('MARKET_CLOSED', marketStatus.reason, {
        instrument: proposal.instrument,
        session: marketStatus.session,
      });
    }
    this.quoteCache.assertFresh(quote);

    // 4. Submit practice order through transport (handles ambiguous network failure without blind retry)
    let orderResult: { transactionId: string; fillPrice: string; units: string };
    try {
      orderResult = await this.transport.submitPracticeOrder({
        clientOrderId: proposal.clientOrderId,
        instrument: proposal.instrument,
        units: proposal.units,
        orderType: proposal.orderType,
        limitPrice: proposal.limitPrice,
        stopLossPrice: proposal.stopLossPrice,
        takeProfitPrice: proposal.takeProfitPrice,
        intent: proposal.intent,
        correlationId,
      });
    } catch (err) {
      // Mark ambiguous and check whether the broker actually recorded the fill
      proposal.status = 'SUBMITTED_AMBIGUOUS';
      this.audit.record(correlationId, 'proposal.submit_ambiguous', 'WARNING', {
        proposalId,
        clientOrderId: proposal.clientOrderId,
        error: err instanceof Error ? err.message : String(err),
      });

      const reconciledTx = await this.reconciliation.findOrderByClientOrderId(
        proposal.clientOrderId,
      );
      if (reconciledTx) {
        proposal.status = 'FILLED';
        proposal.filledTransactionId = reconciledTx.id;
        proposal.fillPrice = reconciledTx.price ?? proposal.referencePrice;

        const reconciled = await this.reconciliation.fullReconcile(
          correlationId,
          instrumentsByName,
          quotesByInstrument,
        );

        this.audit.record(correlationId, 'proposal.ambiguous_recovered_fill', 'OK', {
          proposalId,
          clientOrderId: proposal.clientOrderId,
          transactionId: reconciledTx.id,
        });

        return {
          proposalId: proposal.proposalId,
          correlationId,
          clientOrderId: proposal.clientOrderId,
          status: 'RECONCILED_ALREADY_FILLED',
          transactionId: reconciledTx.id,
          fillPrice: proposal.fillPrice,
          units: proposal.units,
          reconciled: reconciled.exposure.reconciliation.reconciled,
          postSubmissionExposure: reconciled.exposure,
        };
      }

      throw new DomainError(
        'AMBIGUOUS_SUBMISSION_REQUIRES_RECONCILIATION',
        `Order submission for "${proposalId}" returned an ambiguous transport error; no blind retry performed`,
        {
          proposalId,
          clientOrderId: proposal.clientOrderId,
          cause: err instanceof Error ? err.message : String(err),
        },
      );
    }

    // 5. Post-submission transaction & exposure reconciliation
    proposal.status = 'FILLED';
    proposal.filledTransactionId = orderResult.transactionId;
    proposal.fillPrice = orderResult.fillPrice;

    const refreshedQuotes = await this.transport.getPrices();
    const refreshedQuotesMap = new Map(refreshedQuotes.map((q) => [q.instrument, q]));
    const reconciled = await this.reconciliation.fullReconcile(
      correlationId,
      instrumentsByName,
      refreshedQuotesMap,
    );

    this.audit.record(correlationId, 'proposal.submitted_and_reconciled', 'OK', {
      proposalId,
      clientOrderId: proposal.clientOrderId,
      transactionId: orderResult.transactionId,
      fillPrice: orderResult.fillPrice,
      approverId: approvalProof!.approverId,
      reconciled: reconciled.exposure.reconciliation.reconciled,
    });

    return {
      proposalId: proposal.proposalId,
      correlationId,
      clientOrderId: proposal.clientOrderId,
      status: 'FILLED',
      transactionId: orderResult.transactionId,
      fillPrice: orderResult.fillPrice,
      units: orderResult.units,
      reconciled: reconciled.exposure.reconciliation.reconciled,
      postSubmissionExposure: reconciled.exposure,
    };
  }
}
