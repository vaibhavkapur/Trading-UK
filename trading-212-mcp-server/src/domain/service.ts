import crypto from 'node:crypto';
import {
  ApprovalStore,
  InMemoryProposalStore,
  TrustedApprovalAuthority,
} from '../approval/authority.js';
import { computeProposalDigest } from '../approval/digest.js';
import { AuditLogger } from '../audit/auditLogger.js';
import { ALLOWED_DEMO_BASE_URL, ServerConfig } from '../config/config.js';
import {
  calculateNotionalGbp,
  MONEY_SCALE,
  PRICE_SCALE,
  QUANTITY_SCALE,
  ScaledDecimal,
} from './decimal.js';
import {
  AccountSummary,
  ApprovalExecutionResult,
  ApprovalToken,
  CanonicalProposalPayload,
  Instrument,
  Order,
  OrderProposal,
  OrderSide,
  OrderType,
  PollingGuidance,
  Position,
  RateLimitSnapshot,
  TimeValidity,
  Trading212EndpointKey,
} from './types.js';
import {
  ApprovalError,
  ReconciliationError,
  SecurityControlError,
  StaleDataError,
  Trading212McpError,
  UnsupportedOperationError,
  ValidationError,
} from '../errors/providerErrors.js';
import {
  ALLOWED_EXECUTION_ENDPOINT_PATHS,
  ENDPOINT_SPECS,
  QuotaManager,
} from '../quota/quotaManager.js';
import { sanitizeUntrustedText } from '../security/redactor.js';
import { Trading212Transport } from '../transport/types.js';

export interface ListInstrumentsInput {
  readonly query?: string;
  readonly type?: string;
  readonly currencyCode?: string;
  readonly cursor?: string;
  readonly limit?: number;
}

export interface ListInstrumentsOutput {
  readonly items: readonly Instrument[];
  readonly totalMatched: number;
  readonly nextCursor: string | null;
  readonly hasMore: boolean;
  readonly snapshotTimestampUtc: string;
  readonly rateLimit: RateLimitSnapshot;
  readonly pollingGuidance: PollingGuidance;
}

export interface GetAccountOutput {
  readonly summary: AccountSummary;
  readonly rateLimits: readonly RateLimitSnapshot[];
  readonly pollingGuidance: PollingGuidance;
}

export interface GetPositionsInput {
  readonly ticker?: string;
  readonly cursor?: string;
  readonly limit?: number;
}

export interface GetPositionsOutput {
  readonly items: readonly Position[];
  readonly totalPositions: number;
  readonly totalMarketValueGbp: string;
  readonly totalUnrealizedPnlGbp: string;
  readonly nextCursor: string | null;
  readonly hasMore: boolean;
  readonly snapshotTimestampUtc: string;
  readonly rateLimit: RateLimitSnapshot;
  readonly pollingGuidance: PollingGuidance;
}

export interface ListOrdersInput {
  readonly scope?: 'active' | 'history' | 'all';
  readonly ticker?: string;
  readonly cursor?: string;
  readonly limit?: number;
}

export interface ListOrdersOutput {
  readonly scope: 'active' | 'history' | 'all';
  readonly activeOrders: readonly Order[];
  readonly historicalOrders: readonly Order[];
  readonly nextCursor: string | null;
  readonly nextPagePath: string | null;
  readonly hasMore: boolean;
  readonly snapshotTimestampUtc: string;
  readonly rateLimits: readonly RateLimitSnapshot[];
  readonly pollingGuidance: PollingGuidance;
}

export interface ProposeOrderInput {
  readonly ticker: string;
  readonly side: OrderSide;
  readonly orderType: OrderType;
  readonly quantity: string;
  readonly limitPrice?: string;
  readonly stopPrice?: string;
  readonly timeValidity?: TimeValidity;
}

export interface ProposeOrderOutput {
  readonly proposal: OrderProposal;
  readonly approvalInstructions: {
    readonly modelCanApprove: false;
    readonly requiredSurface: 'OUT_OF_BAND_TRUSTED_APPROVAL_SURFACE';
    readonly digestAlgorithm: 'SHA-256';
    readonly expiresAtUtc: string;
    readonly summary: string;
  };
  readonly rateLimits: readonly RateLimitSnapshot[];
}

export interface ApproveDemoOrderInput {
  readonly proposalId: string;
  readonly proposalDigest: string;
  readonly approvalToken?: ApprovalToken;
}

export interface ApproveDemoOrderOutput {
  readonly result: ApprovalExecutionResult;
  readonly rateLimit?: RateLimitSnapshot;
}

export interface Trading212ServiceOptions {
  readonly config: ServerConfig;
  readonly transport: Trading212Transport;
  readonly quotaManager: QuotaManager;
  readonly approvalAuthority: TrustedApprovalAuthority;
  readonly auditLogger: AuditLogger;
  readonly proposalStore?: ApprovalStore;
  readonly clock?: () => Date;
}

/**
 * Core Trading 212 domain service.
 * Enforces exact decimal arithmetic, stale-data checks, demo-only account & endpoint controls,
 * out-of-band approval verification, reconciliation before ambiguous retry, and redacted auditing.
 */
export class Trading212Service {
  private readonly config: ServerConfig;
  private readonly transport: Trading212Transport;
  private readonly quotaManager: QuotaManager;
  private readonly approvalAuthority: TrustedApprovalAuthority;
  private readonly auditLogger: AuditLogger;
  private readonly proposalStore: ApprovalStore;
  private readonly clock: () => Date;

  public constructor(options: Trading212ServiceOptions) {
    this.config = options.config;
    this.transport = options.transport;
    this.quotaManager = options.quotaManager;
    this.approvalAuthority = options.approvalAuthority;
    this.auditLogger = options.auditLogger;
    this.proposalStore = options.proposalStore ?? new InMemoryProposalStore();
    this.clock = options.clock ?? (() => new Date());
  }

  public getProposal(proposalId: string): OrderProposal | undefined {
    return this.proposalStore.get(proposalId);
  }

  public listProposals(): readonly OrderProposal[] {
    return this.proposalStore.list();
  }

  public getRateLimits(): {
    readonly snapshots: readonly RateLimitSnapshot[];
    readonly pollingGuidance: PollingGuidance;
  } {
    return {
      snapshots: this.quotaManager.getAllSnapshots(),
      pollingGuidance: {
        streamingSupported: false,
        deliveryMechanism: 'polling_with_cursor',
        recommendedMinIntervalMs: this.config.quota.minPollIntervalMs,
        note: 'Trading 212 public beta API is REST polling only. Respect per-endpoint x-ratelimit-* headers.',
      },
    };
  }

  public async listInstruments(
    input: ListInstrumentsInput,
    correlationId: string,
  ): Promise<ListInstrumentsOutput> {
    const startMs = Date.now();
    try {
      const res = await this.transport.getInstruments();
      let filtered = res.data.map((inst) => ({
        ...inst,
        name: sanitizeUntrustedText(inst.name, 160),
        shortName: sanitizeUntrustedText(inst.shortName, 40),
      }));

      if (input.query) {
        const q = input.query.trim().toLowerCase();
        filtered = filtered.filter(
          (i) =>
            i.ticker.toLowerCase().includes(q) ||
            i.shortName.toLowerCase().includes(q) ||
            i.name.toLowerCase().includes(q) ||
            i.isin.toLowerCase().includes(q),
        );
      }
      if (input.type) {
        const t = input.type.trim().toUpperCase();
        filtered = filtered.filter((i) => i.type.toUpperCase() === t);
      }
      if (input.currencyCode) {
        const c = input.currencyCode.trim().toUpperCase();
        filtered = filtered.filter((i) => i.currencyCode.toUpperCase() === c);
      }

      const limit = Math.min(Math.max(input.limit ?? 25, 1), 100);
      const offset = parseNonNegativeCursor(input.cursor);
      const pageItems = filtered.slice(offset, offset + limit);
      const nextOffset = offset + pageItems.length;
      const hasMore = nextOffset < filtered.length;

      const output: ListInstrumentsOutput = {
        items: pageItems,
        totalMatched: filtered.length,
        nextCursor: hasMore ? String(nextOffset) : null,
        hasMore,
        snapshotTimestampUtc: res.snapshotTimestampUtc,
        rateLimit: res.rateLimit,
        pollingGuidance: this.quotaManager.buildPollingGuidance('instruments'),
      };

      this.auditLogger.record({
        correlationId,
        actor: 'mcp_client',
        action: 'list_instruments',
        inputs: input,
        outcome: 'SUCCESS',
        durationMs: Date.now() - startMs,
        metadata: { matchedCount: filtered.length, returnedCount: pageItems.length },
      });

      return output;
    } catch (error) {
      this.recordAuditError(correlationId, 'list_instruments', input, startMs, error);
      throw error;
    }
  }

  public async getAccount(correlationId: string): Promise<GetAccountOutput> {
    const startMs = Date.now();
    try {
      const [infoRes, cashRes] = await Promise.all([
        this.transport.getAccountInfo(),
        this.transport.getAccountCash(),
      ]);

      const executionEligible = this.isAccountTypeEligibleForExecution(infoRes.data.accountType);
      const executionEligibilityReason = executionEligible
        ? 'Account is DEMO_INVEST and eligible for explicitly approved demo order intents.'
        : `Account type "${infoRes.data.accountType}" is read-only. Execution via this MCP server is restricted to DEMO_INVEST accounts; ISA and live accounts are blocked.`;

      const output: GetAccountOutput = {
        summary: {
          account: infoRes.data,
          cash: cashRes.data,
          snapshotTimestampUtc: cashRes.snapshotTimestampUtc,
          executionEligible,
          executionEligibilityReason,
        },
        rateLimits: [infoRes.rateLimit, cashRes.rateLimit],
        pollingGuidance: this.quotaManager.buildPollingGuidance('account_cash'),
      };

      this.auditLogger.record({
        correlationId,
        actor: 'mcp_client',
        action: 'get_account',
        inputs: {},
        outcome: 'SUCCESS',
        durationMs: Date.now() - startMs,
        metadata: {
          accountId: infoRes.data.id,
          accountType: infoRes.data.accountType,
          executionEligible,
        },
      });

      return output;
    } catch (error) {
      this.recordAuditError(correlationId, 'get_account', {}, startMs, error);
      throw error;
    }
  }

  public async getPositions(
    input: GetPositionsInput,
    correlationId: string,
  ): Promise<GetPositionsOutput> {
    const startMs = Date.now();
    try {
      const res = await this.transport.getPositions();
      let enriched: Position[] = res.data.map((raw) => {
        const qty = ScaledDecimal.parse(raw.quantity, QUANTITY_SCALE);
        const avgPrice = ScaledDecimal.parse(raw.averagePrice, PRICE_SCALE);
        const curPrice = ScaledDecimal.parse(raw.currentPrice, PRICE_SCALE);
        const marketVal = calculateNotionalGbp(qty, curPrice, raw.currencyCode, 'HALF_EVEN');
        const costBasis = calculateNotionalGbp(qty, avgPrice, raw.currencyCode, 'HALF_EVEN');
        const unrealizedPnl = marketVal.notionalGbp.sub(costBasis.notionalGbp);

        return {
          ...raw,
          quantity: qty.toFixedString(),
          averagePrice: avgPrice.toFixedString(),
          currentPrice: curPrice.toFixedString(),
          marketValueGbp: marketVal.notionalGbp.toFixedString(),
          costBasisGbp: costBasis.notionalGbp.toFixedString(),
          unrealizedPnlGbp: unrealizedPnl.toFixedString(),
        };
      });

      if (input.ticker) {
        const target = input.ticker.trim().toUpperCase();
        enriched = enriched.filter((p) => p.ticker.toUpperCase() === target);
      }

      let totalMarketVal = ScaledDecimal.zero(MONEY_SCALE);
      let totalPnl = ScaledDecimal.zero(MONEY_SCALE);
      for (const pos of enriched) {
        totalMarketVal = totalMarketVal.add(ScaledDecimal.parse(pos.marketValueGbp, MONEY_SCALE));
        totalPnl = totalPnl.add(ScaledDecimal.parse(pos.unrealizedPnlGbp, MONEY_SCALE));
      }

      const limit = Math.min(Math.max(input.limit ?? 25, 1), 100);
      const offset = parseNonNegativeCursor(input.cursor);
      const pageItems = enriched.slice(offset, offset + limit);
      const nextOffset = offset + pageItems.length;
      const hasMore = nextOffset < enriched.length;

      const output: GetPositionsOutput = {
        items: pageItems,
        totalPositions: enriched.length,
        totalMarketValueGbp: totalMarketVal.toFixedString(),
        totalUnrealizedPnlGbp: totalPnl.toFixedString(),
        nextCursor: hasMore ? String(nextOffset) : null,
        hasMore,
        snapshotTimestampUtc: res.snapshotTimestampUtc,
        rateLimit: res.rateLimit,
        pollingGuidance: this.quotaManager.buildPollingGuidance('positions'),
      };

      this.auditLogger.record({
        correlationId,
        actor: 'mcp_client',
        action: 'get_positions',
        inputs: input,
        outcome: 'SUCCESS',
        durationMs: Date.now() - startMs,
        metadata: { totalPositions: enriched.length, returnedCount: pageItems.length },
      });

      return output;
    } catch (error) {
      this.recordAuditError(correlationId, 'get_positions', input, startMs, error);
      throw error;
    }
  }

  public async listOrders(
    input: ListOrdersInput,
    correlationId: string,
  ): Promise<ListOrdersOutput> {
    const startMs = Date.now();
    const scope = input.scope ?? 'all';
    try {
      const rateLimits: RateLimitSnapshot[] = [];
      let activeOrders: readonly Order[] = [];
      let historicalOrders: readonly Order[] = [];
      let nextCursor: string | null = null;
      let nextPagePath: string | null = null;
      let hasMore = false;
      let snapshotTimestampUtc = this.clock().toISOString();

      if (scope === 'active' || scope === 'all') {
        const activeRes = await this.transport.getActiveOrders();
        rateLimits.push(activeRes.rateLimit);
        snapshotTimestampUtc = activeRes.snapshotTimestampUtc;
        activeOrders = input.ticker
          ? activeRes.data.filter((o) => o.ticker.toUpperCase() === input.ticker!.toUpperCase())
          : activeRes.data;
      }

      if (scope === 'history' || scope === 'all') {
        const histRes = await this.transport.getOrderHistory({
          cursor: input.cursor,
          limit: input.limit,
          ticker: input.ticker,
        });
        rateLimits.push(histRes.rateLimit);
        snapshotTimestampUtc = histRes.snapshotTimestampUtc;
        historicalOrders = histRes.data.items;
        nextCursor = histRes.data.nextCursor;
        nextPagePath = histRes.data.nextPagePath;
        hasMore = histRes.data.hasMore;
      }

      const pollingKey: Trading212EndpointKey =
        scope === 'active' ? 'active_orders' : 'order_history';

      const output: ListOrdersOutput = {
        scope,
        activeOrders,
        historicalOrders,
        nextCursor,
        nextPagePath,
        hasMore,
        snapshotTimestampUtc,
        rateLimits,
        pollingGuidance: this.quotaManager.buildPollingGuidance(pollingKey),
      };

      this.auditLogger.record({
        correlationId,
        actor: 'mcp_client',
        action: 'list_orders',
        inputs: input,
        outcome: 'SUCCESS',
        durationMs: Date.now() - startMs,
        metadata: {
          scope,
          activeCount: activeOrders.length,
          historicalCount: historicalOrders.length,
          hasMore,
        },
      });

      return output;
    } catch (error) {
      this.recordAuditError(correlationId, 'list_orders', input, startMs, error);
      throw error;
    }
  }

  /**
   * Creates an immutable, expiring demo-only order proposal.
   * NEVER executes an order and NEVER issues an approval token.
   */
  public async proposeOrder(
    input: ProposeOrderInput,
    correlationId: string,
  ): Promise<ProposeOrderOutput> {
    const startMs = Date.now();
    try {
      this.assertDemoBaseUrlConfigured();
      const targetEndpointPath = this.resolveExecutionEndpointPath(input.orderType);

      const [infoRes, cashRes, instrumentsRes, positionsRes] = await Promise.all([
        this.transport.getAccountInfo(),
        this.transport.getAccountCash(),
        this.transport.getInstruments(),
        this.transport.getPositions(),
      ]);

      // 1. Account type enforcement (DEMO_INVEST only; block ISA / LIVE_INVEST / CFD)
      if (!this.isAccountTypeEligibleForExecution(infoRes.data.accountType)) {
        throw new UnsupportedOperationError(
          'ACCOUNT_TYPE_NOT_ALLOWED_FOR_EXECUTION',
          `Demo order proposals are blocked for account type "${infoRes.data.accountType}". Only DEMO_INVEST accounts are permitted; ISA and live Invest/CFD accounts are unsupported for execution.`,
          { accountType: infoRes.data.accountType },
        );
      }

      // 2. Stale-data freshness enforcement
      const snapshotTimestampUtc = cashRes.snapshotTimestampUtc;
      this.assertDataFresh(snapshotTimestampUtc, 'account_cash');
      this.assertDataFresh(instrumentsRes.snapshotTimestampUtc, 'instruments');

      // 3. Order type and price parameter validation
      if (!this.config.limits.allowedOrderTypes.includes(input.orderType)) {
        throw new ValidationError(`Order type "${input.orderType}" is not enabled in configuration.`);
      }

      const quantity = parsePositiveDecimal(input.quantity, QUANTITY_SCALE, 'quantity');
      const limitPrice = input.limitPrice
        ? parsePositiveDecimal(input.limitPrice, PRICE_SCALE, 'limitPrice')
        : null;
      const stopPrice = input.stopPrice
        ? parsePositiveDecimal(input.stopPrice, PRICE_SCALE, 'stopPrice')
        : null;

      validateOrderTypePrices(input.orderType, limitPrice, stopPrice);

      if (
        !this.config.limits.allowFractionalOnLimitOrders &&
        input.orderType !== 'MARKET' &&
        !quantity.isWholeNumber()
      ) {
        throw new UnsupportedOperationError(
          'FRACTIONAL_NON_MARKET_UNSUPPORTED',
          `Trading 212 does not support fractional share quantities (${quantity.toFixedString()}) on ${input.orderType} orders.`,
          { orderType: input.orderType, quantity: quantity.toFixedString() },
        );
      }

      // 4. Instrument lookup and quantity bounds
      const instrument = instrumentsRes.data.find((i) => i.ticker === input.ticker);
      if (!instrument) {
        throw new ValidationError(
          `Instrument "${input.ticker}" was not found in Trading 212 tradable instruments.`,
        );
      }

      const configMinQty = ScaledDecimal.parse(this.config.limits.minOrderQuantity, QUANTITY_SCALE);
      const configMaxQty = ScaledDecimal.parse(this.config.limits.maxOrderQuantity, QUANTITY_SCALE);
      const instMinQty = ScaledDecimal.parse(instrument.minTradeQuantity, QUANTITY_SCALE);
      const instMaxQty = ScaledDecimal.parse(instrument.maxOpenQuantity, QUANTITY_SCALE);

      const effectiveMinQty = configMinQty.compare(instMinQty) >= 0 ? configMinQty : instMinQty;
      const effectiveMaxQty = configMaxQty.compare(instMaxQty) <= 0 ? configMaxQty : instMaxQty;

      if (quantity.compare(effectiveMinQty) < 0) {
        throw new ValidationError(
          `Order quantity ${quantity.toFixedString()} is below minimum ${effectiveMinQty.toFixedString()}.`,
        );
      }
      if (quantity.compare(effectiveMaxQty) > 0) {
        throw new ValidationError(
          `Order quantity ${quantity.toFixedString()} exceeds maximum allowed quantity ${effectiveMaxQty.toFixedString()}.`,
        );
      }

      // 5. Reference price & exact GBP notional check
      const existingPosition = positionsRes.data.find((p) => p.ticker === instrument.ticker);
      const referencePriceRaw =
        limitPrice?.toFixedString() ??
        stopPrice?.toFixedString() ??
        existingPosition?.currentPrice ??
        instrument.referencePrice;

      if (!referencePriceRaw) {
        throw new ValidationError(
          `No reference price is available for "${instrument.ticker}" to validate GBP notional limits.`,
        );
      }

      const referencePrice = ScaledDecimal.parse(referencePriceRaw, PRICE_SCALE);
      const { notionalGbp } = calculateNotionalGbp(
        quantity,
        referencePrice,
        instrument.currencyCode,
        'HALF_EVEN',
      );
      const maxNotionalGbp = ScaledDecimal.parse(
        this.config.limits.maxOrderNotionalGbp,
        MONEY_SCALE,
      );

      if (notionalGbp.compare(maxNotionalGbp) > 0) {
        throw new ValidationError(
          `Estimated order notional £${notionalGbp.toFixedString()} exceeds configured limit £${maxNotionalGbp.toFixedString()}.`,
          {
            estimatedNotionalGbp: notionalGbp.toFixedString(),
            maxOrderNotionalGbp: maxNotionalGbp.toFixedString(),
          },
        );
      }

      // 6. Cash or position availability check
      if (input.side === 'BUY') {
        const freeCash = ScaledDecimal.parse(cashRes.data.free, MONEY_SCALE);
        if (notionalGbp.compare(freeCash) > 0) {
          throw new ValidationError(
            `Estimated BUY notional £${notionalGbp.toFixedString()} exceeds available demo free cash £${freeCash.toFixedString()}.`,
          );
        }
      } else {
        const maxSell = existingPosition
          ? ScaledDecimal.parse(existingPosition.maxSell, QUANTITY_SCALE)
          : ScaledDecimal.zero(QUANTITY_SCALE);
        if (quantity.compare(maxSell) > 0) {
          throw new UnsupportedOperationError(
            'SHORT_SELLING_UNSUPPORTED',
            `SELL quantity ${quantity.toFixedString()} exceeds sellable equity position ${maxSell.toFixedString()}. Short selling is unsupported on Trading 212 Equity Invest accounts.`,
          );
        }
      }

      // 7. Build canonical immutable proposal & digest
      const now = this.clock();
      const expiresAt = new Date(now.getTime() + this.config.limits.proposalTtlSeconds * 1000);
      const proposalId = `prop_${crypto.randomBytes(8).toString('hex')}`;

      const payload: CanonicalProposalPayload = {
        schemaVersion: '1',
        proposalId,
        correlationId,
        configVersion: this.config.configVersion,
        accountId: infoRes.data.id,
        accountType: infoRes.data.accountType,
        targetBaseUrl: this.transport.baseUrl,
        targetEndpointPath,
        ticker: instrument.ticker,
        side: input.side,
        orderType: input.orderType,
        quantity: quantity.toFixedString(),
        limitPrice: limitPrice ? limitPrice.toFixedString() : null,
        stopPrice: stopPrice ? stopPrice.toFixedString() : null,
        timeValidity: input.timeValidity ?? 'DAY',
        quoteCurrencyCode: instrument.currencyCode,
        referencePrice: referencePrice.toFixedString(),
        estimatedNotionalGbp: notionalGbp.toFixedString(),
        roundingMode: 'HALF_EVEN',
        dataSnapshotTimestampUtc: snapshotTimestampUtc,
        createdAtUtc: now.toISOString(),
        expiresAtUtc: expiresAt.toISOString(),
      };

      const proposalDigest = computeProposalDigest(payload);
      const proposal: OrderProposal = {
        payload,
        proposalDigest,
        status: 'PENDING_EXTERNAL_APPROVAL',
      };

      this.proposalStore.save(proposal);

      const output: ProposeOrderOutput = {
        proposal,
        approvalInstructions: {
          modelCanApprove: false,
          requiredSurface: 'OUT_OF_BAND_TRUSTED_APPROVAL_SURFACE',
          digestAlgorithm: 'SHA-256',
          expiresAtUtc: payload.expiresAtUtc,
          summary: `Demo order proposal ${proposalId} (${payload.side} ${payload.quantity} ${payload.ticker}, est. £${payload.estimatedNotionalGbp} GBP) requires out-of-band human approval signing digest ${proposalDigest} before ${payload.expiresAtUtc}.`,
        },
        rateLimits: [
          infoRes.rateLimit,
          cashRes.rateLimit,
          instrumentsRes.rateLimit,
          positionsRes.rateLimit,
        ],
      };

      this.auditLogger.record({
        correlationId,
        actor: 'mcp_client',
        action: 'propose_order',
        inputs: input,
        outcome: 'SUCCESS',
        durationMs: Date.now() - startMs,
        metadata: {
          proposalId,
          proposalDigest,
          estimatedNotionalGbp: payload.estimatedNotionalGbp,
          expiresAtUtc: payload.expiresAtUtc,
        },
      });

      return output;
    } catch (error) {
      this.recordAuditError(correlationId, 'propose_order', input, startMs, error);
      throw error;
    }
  }

  /**
   * Executes an expiring demo order proposal ONLY with a verified out-of-band ApprovalToken.
   * Refuses missing/forged/replayed/expired/mutated approvals, non-demo accounts,
   * disallowed endpoints, stale snapshots, and un-reconciled ambiguous retries.
   */
  public async approveDemoOrder(
    input: ApproveDemoOrderInput,
    correlationId: string,
  ): Promise<ApproveDemoOrderOutput> {
    const startMs = Date.now();
    try {
      this.assertDemoBaseUrlConfigured();

      if (!input.approvalToken) {
        throw new ApprovalError(
          'APPROVAL_REQUIRED_OUT_OF_BAND',
          'Execution refused: approve_demo_order requires a signed out-of-band ApprovalToken from the separate trusted approval surface. Models cannot self-approve orders.',
          { proposalId: input.proposalId },
        );
      }

      const proposal = this.proposalStore.get(input.proposalId);
      if (!proposal) {
        throw new ApprovalError(
          'PROPOSAL_NOT_FOUND',
          `Order proposal "${input.proposalId}" does not exist.`,
        );
      }

      // Integrity check: recompute canonical digest to catch any mutation
      const recomputedDigest = computeProposalDigest(proposal.payload);
      if (recomputedDigest !== proposal.proposalDigest) {
        proposal.status = 'REJECTED';
        this.proposalStore.save(proposal);
        throw new ApprovalError(
          'PROPOSAL_MUTATED',
          'Order proposal payload no longer matches its immutable digest. Execution refused.',
          { proposalId: input.proposalId },
        );
      }

      if (input.proposalDigest !== recomputedDigest) {
        throw new ApprovalError(
          'PROPOSAL_DIGEST_MISMATCH',
          'Provided proposalDigest does not match the stored immutable proposal digest.',
          { proposalId: input.proposalId },
        );
      }

      // Replay / lifecycle state checks
      if (proposal.status === 'EXECUTED') {
        throw new ApprovalError(
          'PROPOSAL_ALREADY_EXECUTED',
          `Proposal "${input.proposalId}" was already executed (orderId=${proposal.executedOrderId}). Replayed execution refused.`,
        );
      }
      if (proposal.status === 'CANCELLED' || proposal.status === 'REJECTED') {
        throw new ApprovalError(
          'PROPOSAL_NOT_EXECUTABLE',
          `Proposal "${input.proposalId}" is in terminal status "${proposal.status}".`,
        );
      }

      // Ambiguous prior submission -> reconcile before any retry!
      if (proposal.status === 'SUBMISSION_AMBIGUOUS') {
        this.approvalAuthority.verifyAndConsumeToken(input.approvalToken, proposal, {
          allowReconciliationReuse: true,
        });
        const reconciled = await this.reconcileAmbiguousProposal(
          proposal,
          input.approvalToken.approverId,
          correlationId,
        );
        this.auditLogger.record({
          correlationId,
          actor: 'mcp_client',
          action: 'approve_demo_order',
          inputs: {
            proposalId: input.proposalId,
            proposalDigest: input.proposalDigest,
            approverId: input.approvalToken.approverId,
          },
          outcome: 'SUCCESS',
          durationMs: Date.now() - startMs,
          metadata: {
            reconciledBeforeRetry: true,
            orderId: reconciled.order.id,
          },
        });
        return { result: reconciled };
      }

      // Expiry check
      const now = this.clock();
      if (now.getTime() > Date.parse(proposal.payload.expiresAtUtc)) {
        proposal.status = 'EXPIRED';
        this.proposalStore.save(proposal);
        throw new ApprovalError(
          'PROPOSAL_EXPIRED',
          `Proposal "${input.proposalId}" expired at ${proposal.payload.expiresAtUtc}. Create a fresh proposal instead.`,
        );
      }

      // Cryptographic out-of-band approval verification & single-use nonce consumption
      this.approvalAuthority.verifyAndConsumeToken(input.approvalToken, proposal);

      // Re-verify endpoint allowlist and account type at execution time
      if (proposal.payload.targetBaseUrl !== ALLOWED_DEMO_BASE_URL) {
        throw new SecurityControlError(
          'LIVE_ENDPOINT_PROHIBITED',
          'Proposal targets a non-demo base URL and is permanently blocked.',
        );
      }
      if (!ALLOWED_EXECUTION_ENDPOINT_PATHS.has(proposal.payload.targetEndpointPath)) {
        throw new SecurityControlError(
          'ENDPOINT_NOT_ALLOWLISTED',
          `Proposal endpoint "${proposal.payload.targetEndpointPath}" is not allowlisted for demo execution.`,
        );
      }

      if (!this.isAccountTypeEligibleForExecution(proposal.payload.accountType)) {
        throw new UnsupportedOperationError(
          'ACCOUNT_TYPE_NOT_ALLOWED_FOR_EXECUTION',
          `Execution blocked: proposal account type "${proposal.payload.accountType}" is not DEMO_INVEST.`,
          { accountType: proposal.payload.accountType },
        );
      }

      // Perform a fresh account_info verification whenever the 1 req / 30s quota allows it
      if (this.quotaManager.getSnapshot('account_info').remaining > 0) {
        const infoRes = await this.transport.getAccountInfo();
        if (!this.isAccountTypeEligibleForExecution(infoRes.data.accountType)) {
          throw new UnsupportedOperationError(
            'ACCOUNT_TYPE_NOT_ALLOWED_FOR_EXECUTION',
            `Execution blocked: live account check returned "${infoRes.data.accountType}", not DEMO_INVEST.`,
            { accountType: infoRes.data.accountType },
          );
        }
      }

      // Stale-data re-check before execution
      this.assertDataFresh(proposal.payload.dataSnapshotTimestampUtc, 'proposal_snapshot');

      // Re-enforce quantity & notional limits against current config
      const qty = ScaledDecimal.parse(proposal.payload.quantity, QUANTITY_SCALE);
      const maxQty = ScaledDecimal.parse(this.config.limits.maxOrderQuantity, QUANTITY_SCALE);
      const notional = ScaledDecimal.parse(proposal.payload.estimatedNotionalGbp, MONEY_SCALE);
      const maxNotional = ScaledDecimal.parse(this.config.limits.maxOrderNotionalGbp, MONEY_SCALE);
      if (qty.compare(maxQty) > 0 || notional.compare(maxNotional) > 0) {
        throw new SecurityControlError(
          'EXECUTION_LIMIT_EXCEEDED',
          'Proposal exceeds configured quantity or notional execution limits.',
        );
      }

      // Submit to demo transport
      try {
        const submitRes = await this.transport.submitDemoOrder({
          correlationId,
          proposalId: proposal.payload.proposalId,
          ticker: proposal.payload.ticker,
          side: proposal.payload.side,
          orderType: proposal.payload.orderType,
          quantity: proposal.payload.quantity,
          limitPrice: proposal.payload.limitPrice,
          stopPrice: proposal.payload.stopPrice,
          timeValidity: proposal.payload.timeValidity,
          endpointPath: proposal.payload.targetEndpointPath,
        });

        const executedAtUtc = this.clock().toISOString();
        proposal.status = 'EXECUTED';
        proposal.executedOrderId = submitRes.data.id;
        proposal.approvedBy = input.approvalToken.approverId;
        proposal.approvedAtUtc = input.approvalToken.issuedAtUtc;
        proposal.executedAtUtc = executedAtUtc;
        this.proposalStore.save(proposal);

        const result: ApprovalExecutionResult = {
          proposalId: proposal.payload.proposalId,
          proposalDigest: proposal.proposalDigest,
          status: 'EXECUTED',
          order: submitRes.data,
          approvedBy: input.approvalToken.approverId,
          executedAtUtc,
          correlationId,
          reconciledBeforeRetry: false,
        };

        this.auditLogger.record({
          correlationId,
          actor: 'mcp_client',
          action: 'approve_demo_order',
          inputs: {
            proposalId: input.proposalId,
            proposalDigest: input.proposalDigest,
            approverId: input.approvalToken.approverId,
          },
          outcome: 'SUCCESS',
          durationMs: Date.now() - startMs,
          metadata: {
            orderId: submitRes.data.id,
            ticker: proposal.payload.ticker,
            quantity: proposal.payload.quantity,
            estimatedNotionalGbp: proposal.payload.estimatedNotionalGbp,
          },
        });

        return { result, rateLimit: submitRes.rateLimit };
      } catch (submitError) {
        if (
          submitError instanceof Trading212McpError &&
          (submitError.code === 'PROVIDER_TIMEOUT' || submitError.code === 'PROVIDER_NETWORK_ERROR')
        ) {
          proposal.status = 'SUBMISSION_AMBIGUOUS';
          proposal.ambiguityReason = submitError.message;
          this.proposalStore.save(proposal);
          throw new ReconciliationError(
            'SUBMISSION_AMBIGUOUS_RECONCILE_REQUIRED',
            `Demo order submission outcome for "${proposal.payload.proposalId}" is ambiguous (${submitError.code}). Proposal marked SUBMISSION_AMBIGUOUS; re-invoking approve_demo_order will reconcile active orders before refusing duplicate submission.`,
            { proposalId: proposal.payload.proposalId, originalCode: submitError.code },
          );
        }
        throw submitError;
      }
    } catch (error) {
      this.recordAuditError(
        correlationId,
        'approve_demo_order',
        { proposalId: input.proposalId, proposalDigest: input.proposalDigest },
        startMs,
        error,
      );
      throw error;
    }
  }

  private async reconcileAmbiguousProposal(
    proposal: OrderProposal,
    approverId: string,
    correlationId: string,
  ): Promise<ApprovalExecutionResult> {
    const activeOrdersRes = await this.transport.getActiveOrders();
    proposal.lastReconciliationAtUtc = this.clock().toISOString();

    const matched = activeOrdersRes.data.find(
      (o) =>
        o.clientCorrelationId === proposal.payload.proposalId ||
        (o.ticker === proposal.payload.ticker &&
          o.side === proposal.payload.side &&
          o.quantity === proposal.payload.quantity &&
          Date.parse(o.creationTime) >= Date.parse(proposal.payload.createdAtUtc)),
    );

    if (matched) {
      const executedAtUtc = this.clock().toISOString();
      proposal.status = 'EXECUTED';
      proposal.executedOrderId = matched.id;
      proposal.approvedBy = approverId;
      proposal.executedAtUtc = executedAtUtc;
      this.proposalStore.save(proposal);

      return {
        proposalId: proposal.payload.proposalId,
        proposalDigest: proposal.proposalDigest,
        status: 'RECONCILED_EXISTING',
        order: matched,
        approvedBy: approverId,
        executedAtUtc,
        correlationId,
        reconciledBeforeRetry: true,
      };
    }

    proposal.status = 'REJECTED';
    this.proposalStore.save(proposal);
    throw new ReconciliationError(
      'RECONCILIATION_ORDER_NOT_FOUND',
      `Reconciliation checked active orders for ambiguous proposal "${proposal.payload.proposalId}" and found no matching order. Automatic blind retry is prohibited; create and approve a new proposal if still desired.`,
      { proposalId: proposal.payload.proposalId },
    );
  }

  private assertDemoBaseUrlConfigured(): void {
    if (this.transport.baseUrl !== ALLOWED_DEMO_BASE_URL) {
      throw new SecurityControlError(
        'LIVE_ENDPOINT_PROHIBITED',
        `Transport base URL "${this.transport.baseUrl}" is not the allowlisted Trading 212 demo host.`,
      );
    }
  }

  private isAccountTypeEligibleForExecution(accountType: string): boolean {
    return (this.config.account.allowedAccountTypesForExecution as readonly string[]).includes(
      accountType,
    );
  }

  private resolveExecutionEndpointPath(orderType: OrderType): string {
    switch (orderType) {
      case 'MARKET':
        return ENDPOINT_SPECS.place_market_order.path;
      case 'LIMIT':
        return ENDPOINT_SPECS.place_limit_order.path;
      case 'STOP':
        return ENDPOINT_SPECS.place_stop_order.path;
      case 'STOP_LIMIT':
        return ENDPOINT_SPECS.place_stop_limit_order.path;
    }
  }

  private assertDataFresh(snapshotTimestampUtc: string, label: string): void {
    const snapMs = Date.parse(snapshotTimestampUtc);
    if (Number.isNaN(snapMs)) {
      throw new StaleDataError(`Invalid timestamp on ${label} snapshot.`);
    }
    const ageSeconds = (this.clock().getTime() - snapMs) / 1000;
    if (ageSeconds > this.config.limits.maxDataAgeSeconds) {
      throw new StaleDataError(
        `Refusing execution workflow because ${label} data is stale (${Math.round(ageSeconds)}s old > max ${this.config.limits.maxDataAgeSeconds}s).`,
        {
          label,
          snapshotTimestampUtc,
          ageSeconds: Math.round(ageSeconds),
          maxDataAgeSeconds: this.config.limits.maxDataAgeSeconds,
        },
      );
    }
  }

  private recordAuditError(
    correlationId: string,
    action: string,
    inputs: unknown,
    startMs: number,
    error: unknown,
  ): void {
    const isSecurityOrApproval =
      error instanceof Trading212McpError &&
      (error.category === 'APPROVAL' ||
        error.category === 'SECURITY' ||
        error.category === 'UNSUPPORTED_OPERATION');
    this.auditLogger.record({
      correlationId,
      actor: 'mcp_client',
      action,
      inputs,
      outcome: isSecurityOrApproval ? 'DENIED' : 'ERROR',
      errorCode: error instanceof Trading212McpError ? error.code : 'INTERNAL_ERROR',
      durationMs: Date.now() - startMs,
    });
  }
}

function parseNonNegativeCursor(cursor: string | undefined): number {
  if (!cursor) return 0;
  if (!/^\d+$/.test(cursor.trim())) {
    throw new ValidationError(`Invalid pagination cursor: "${cursor}"`);
  }
  return Number.parseInt(cursor.trim(), 10);
}

function parsePositiveDecimal(raw: string, scale: number, fieldName: string): ScaledDecimal {
  try {
    const parsed = ScaledDecimal.parse(raw, scale);
    if (!parsed.isPositive()) {
      throw new ValidationError(`${fieldName} must be strictly positive.`);
    }
    return parsed;
  } catch (error) {
    if (error instanceof ValidationError) throw error;
    throw new ValidationError(
      `Invalid ${fieldName}: ${error instanceof Error ? error.message : String(error)}`,
    );
  }
}

function validateOrderTypePrices(
  orderType: OrderType,
  limitPrice: ScaledDecimal | null,
  stopPrice: ScaledDecimal | null,
): void {
  switch (orderType) {
    case 'MARKET':
      if (limitPrice !== null || stopPrice !== null) {
        throw new ValidationError('MARKET orders must not specify limitPrice or stopPrice.');
      }
      return;
    case 'LIMIT':
      if (limitPrice === null || stopPrice !== null) {
        throw new ValidationError('LIMIT orders require limitPrice and must not specify stopPrice.');
      }
      return;
    case 'STOP':
      if (stopPrice === null || limitPrice !== null) {
        throw new ValidationError('STOP orders require stopPrice and must not specify limitPrice.');
      }
      return;
    case 'STOP_LIMIT':
      if (limitPrice === null || stopPrice === null) {
        throw new ValidationError('STOP_LIMIT orders require both limitPrice and stopPrice.');
      }
      return;
  }
}
