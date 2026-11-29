import { McpServer } from '@modelcontextprotocol/sdk/server/mcp.js';
import { AuditLogger } from '../domain/audit.js';
import { Decimal } from '../domain/decimal.js';
import { computeExposureReport } from '../domain/exposure.js';
import { calculateFxRisk } from '../domain/fx-calculator.js';
import { evaluateFxMarketStatus } from '../domain/market-hours.js';
import { PracticeProposalService } from '../domain/proposals.js';
import { QuoteCache } from '../domain/quote-cache.js';
import { ReconciliationService } from '../domain/reconciliation.js';
import {
  HumanApprovalAuthority,
  PracticeTokenAdapter,
  sanitizeUntrustedText,
  wrapUntrustedToolOutput,
  type UntrustedEnvelope,
} from '../domain/security.js';
import {
  DomainError,
  type Clock,
  type PriceQuote,
  type ServerConfig,
} from '../domain/types.js';
import type { BrokerTransport } from '../transport/types.js';
import {
  calculateRiskInputSchema,
  createPracticeProposalInputSchema,
  getExposureInputSchema,
  getPricesInputSchema,
  getTransactionsInputSchema,
  listInstrumentsInputSchema,
  reconcileAccountInputSchema,
  submitPracticeProposalInputSchema,
  type CalculateRiskInput,
  type CreatePracticeProposalInput,
  type GetExposureInput,
  type GetPricesInput,
  type GetTransactionsInput,
  type ListInstrumentsInput,
  type SubmitPracticeProposalInput,
} from './schemas.js';

export interface OandaMcpAppOptions {
  config: ServerConfig;
  transport: BrokerTransport;
  approvalAuthority: HumanApprovalAuthority;
  tokenAdapter?: PracticeTokenAdapter;
  clock?: Clock;
}

export class OandaMcpApplication {
  readonly config: ServerConfig;
  readonly transport: BrokerTransport;
  readonly quoteCache: QuoteCache;
  readonly audit: AuditLogger;
  readonly reconciliation: ReconciliationService;
  readonly proposals: PracticeProposalService;
  readonly clock: Clock;

  constructor(options: OandaMcpAppOptions) {
    this.config = options.config;
    this.transport = options.transport;
    this.clock = options.clock ?? (() => new Date());
    const tokenAdapter = options.tokenAdapter ?? new PracticeTokenAdapter();

    this.quoteCache = new QuoteCache(this.config.quoteMaxAgeMs, this.clock);
    this.audit = new AuditLogger(
      this.config.configVersion,
      this.clock,
      () => tokenAdapter.getKnownSecrets(),
    );
    this.reconciliation = new ReconciliationService(
      this.transport,
      this.quoteCache,
      this.audit,
      this.clock,
    );
    this.proposals = new PracticeProposalService({
      config: this.config,
      transport: this.transport,
      quoteCache: this.quoteCache,
      reconciliation: this.reconciliation,
      approvalAuthority: options.approvalAuthority,
      audit: this.audit,
      clock: this.clock,
    });
  }

  async listInstruments(
    rawInput: ListInstrumentsInput = {},
  ): Promise<UntrustedEnvelope<Record<string, unknown>>> {
    const input = listInstrumentsInputSchema.parse(rawInput);
    const correlationId = this.audit.newCorrelationId('inst');
    const now = this.clock();

    const instruments = await this.transport.listInstruments();
    const indicators: string[] = [];

    const filtered = instruments
      .filter((inst) => (input.type ? inst.type === input.type : true))
      .filter((inst) =>
        input.currencyFilter
          ? inst.baseCurrency === input.currencyFilter ||
            inst.quoteCurrency === input.currencyFilter
          : true,
      )
      .map((inst) => {
        const cleanDisplay = sanitizeUntrustedText(inst.displayName);
        if (cleanDisplay.injectionSuspected) {
          indicators.push(...cleanDisplay.indicators);
        }
        return {
          ...inst,
          displayName: cleanDisplay.sanitized,
        };
      });

    this.audit.record(correlationId, 'tool.list_instruments', 'OK', {
      count: filtered.length,
      injectionSuspected: indicators.length > 0,
    });

    return wrapUntrustedToolOutput(
      'list_instruments',
      correlationId,
      this.config.configVersion,
      now.toISOString(),
      {
        environment: this.config.environment,
        accountId: this.config.accountId,
        marketStatus: evaluateFxMarketStatus(now),
        instruments: filtered,
      },
      [...new Set(indicators)],
    );
  }

  async getPrices(
    rawInput: GetPricesInput,
  ): Promise<UntrustedEnvelope<Record<string, unknown>>> {
    const input = getPricesInputSchema.parse(rawInput);
    const correlationId = this.audit.newCorrelationId('px');
    const now = this.clock();
    const useCache = input.useCache ?? true;

    const resolved: PriceQuote[] = [];
    const missing: string[] = [];

    if (useCache) {
      for (const inst of input.instruments) {
        const cached = this.quoteCache.get(inst, false);
        if (cached) {
          resolved.push(cached);
        } else {
          missing.push(inst);
        }
      }
    } else {
      missing.push(...input.instruments);
    }

    if (missing.length > 0) {
      const fresh = await this.transport.getPrices(missing);
      this.quoteCache.putMany(fresh);
      resolved.push(...fresh);
    }

    const byName = new Map(resolved.map((q) => [q.instrument, q]));
    const ordered = input.instruments
      .map((name) => byName.get(name))
      .filter((q): q is PriceQuote => Boolean(q))
      .map((q) => ({
        ...q,
        marketStatus: evaluateFxMarketStatus(now, q),
      }));

    this.audit.record(correlationId, 'tool.get_prices', 'OK', {
      instruments: input.instruments,
      cacheHits: input.instruments.length - missing.length,
      fetchedCount: missing.length,
    });

    return wrapUntrustedToolOutput(
      'get_prices',
      correlationId,
      this.config.configVersion,
      now.toISOString(),
      {
        quoteMaxAgeMs: this.config.quoteMaxAgeMs,
        prices: ordered,
      },
    );
  }

  async getExposure(
    rawInput: GetExposureInput = {},
  ): Promise<UntrustedEnvelope<Record<string, unknown>>> {
    const input = getExposureInputSchema.parse(rawInput);
    const correlationId = this.audit.newCorrelationId('exp');
    const now = this.clock();

    const [account, instruments, quotes] = await Promise.all([
      this.transport.getAccountSnapshot(),
      this.transport.listInstruments(),
      this.transport.getPrices(),
    ]);
    this.quoteCache.putMany(quotes);

    const aliasCheck = sanitizeUntrustedText(account.alias);
    const indicators = aliasCheck.injectionSuspected ? [...aliasCheck.indicators] : [];

    const instrumentsByName = new Map(instruments.map((i) => [i.name, i]));
    const quotesByInstrument = new Map(quotes.map((q) => [q.instrument, q]));

    const report = computeExposureReport(
      account,
      instrumentsByName,
      quotesByInstrument,
      now.toISOString(),
    );

    this.audit.record(correlationId, 'tool.get_exposure', 'OK', {
      accountId: account.accountId,
      navAccountCcy: report.reconciliation.navAccountCcy,
      reconciled: report.reconciliation.reconciled,
      positionCount: report.positions.length,
    });

    const data: Record<string, unknown> = {
      accountId: report.accountId,
      accountAlias: aliasCheck.sanitized,
      accountCurrency: report.accountCurrency,
      asOf: report.asOf,
      lastTransactionID: report.lastTransactionID,
      marketStatus: evaluateFxMarketStatus(now),
      currencyExposures: report.currencyExposures,
      reconciliation: report.reconciliation,
    };

    if (input.includePositionBreakdown ?? true) {
      data['positions'] = report.positions;
    }

    return wrapUntrustedToolOutput(
      'get_exposure',
      correlationId,
      this.config.configVersion,
      now.toISOString(),
      data,
      [...new Set(indicators)],
    );
  }

  async getTransactions(
    rawInput: GetTransactionsInput = {},
  ): Promise<UntrustedEnvelope<Record<string, unknown>>> {
    const input = getTransactionsInputSchema.parse(rawInput);
    const correlationId = this.audit.newCorrelationId('tx');
    const now = this.clock();

    const delta = await this.reconciliation.pollTransactionsWithGapRecovery(
      input.sinceTransactionID,
      correlationId,
    );

    const indicators: string[] = [];
    const limit = input.limit ?? 50;
    const sanitizedTxs = delta.transactions.slice(-limit).map((tx) => {
      if (!tx.comment) {
        return tx;
      }
      const clean = sanitizeUntrustedText(tx.comment);
      if (clean.injectionSuspected) {
        indicators.push(...clean.indicators);
      }
      return {
        ...tx,
        comment: clean.sanitized,
      };
    });

    return wrapUntrustedToolOutput(
      'get_transactions',
      correlationId,
      this.config.configVersion,
      now.toISOString(),
      {
        accountId: delta.accountId,
        sinceTransactionID: delta.sinceTransactionID,
        lastTransactionID: delta.lastTransactionID,
        gapDetected: delta.gapDetected,
        missingTransactionIDs: delta.missingTransactionIDs,
        snapshotRefreshed: delta.snapshotRefreshed,
        transactions: sanitizedTxs,
      },
      [...new Set(indicators)],
    );
  }

  async calculateRisk(
    rawInput: CalculateRiskInput,
  ): Promise<UntrustedEnvelope<Record<string, unknown>>> {
    const input = calculateRiskInputSchema.parse(rawInput);
    const correlationId = this.audit.newCorrelationId('risk');
    const now = this.clock();

    const [account, instruments, quotes] = await Promise.all([
      this.transport.getAccountSnapshot(),
      this.transport.listInstruments(),
      this.transport.getPrices(),
    ]);
    this.quoteCache.putMany(quotes);

    const instrumentsByName = new Map(instruments.map((i) => [i.name, i]));
    const quotesByInstrument = new Map(quotes.map((q) => [q.instrument, q]));
    const spec = instrumentsByName.get(input.instrument);
    if (!spec) {
      throw new DomainError('INSTRUMENT_NOT_FOUND', `Unknown instrument "${input.instrument}"`);
    }
    const quote = quotesByInstrument.get(spec.name);
    if (!quote) {
      throw new DomainError('STALE_QUOTE', `No quote available for ${spec.name}`);
    }

    const exposure = computeExposureReport(
      account,
      instrumentsByName,
      quotesByInstrument,
      now.toISOString(),
    );
    const nav = Decimal.parse(exposure.reconciliation.navAccountCcy);

    const risk = calculateFxRisk({
      instrument: spec,
      side: input.side,
      units: input.units,
      quote,
      quotesByInstrument,
      accountCurrency: this.config.accountCurrency,
      accountNavAccountCcy: nav,
      entryPriceOverride: input.entryPrice,
      stopLossPrice: input.stopLossPrice,
    });

    this.audit.record(correlationId, 'tool.calculate_risk', 'OK', {
      instrument: spec.name,
      side: input.side,
      units: risk.units,
      notionalAccountCcy: risk.notionalAccountCcy,
    });

    return wrapUntrustedToolOutput(
      'calculate_risk',
      correlationId,
      this.config.configVersion,
      now.toISOString(),
      { risk },
    );
  }

  async createPracticeProposal(
    rawInput: CreatePracticeProposalInput,
  ): Promise<UntrustedEnvelope<Record<string, unknown>>> {
    const input = createPracticeProposalInputSchema.parse(rawInput);
    const correlationId = this.audit.newCorrelationId('prop');
    const now = this.clock();

    const proposal = await this.proposals.createProposal(input, correlationId);
    return wrapUntrustedToolOutput(
      'create_practice_proposal',
      correlationId,
      this.config.configVersion,
      now.toISOString(),
      { proposal },
    );
  }

  async submitPracticeProposal(
    rawInput: SubmitPracticeProposalInput,
  ): Promise<UntrustedEnvelope<Record<string, unknown>>> {
    const input = submitPracticeProposalInputSchema.parse(rawInput);
    const correlationId = this.audit.newCorrelationId('sub');
    const now = this.clock();

    const result = await this.proposals.submitProposal(
      input.proposalId,
      input.approvalProof,
      correlationId,
    );
    return wrapUntrustedToolOutput(
      'submit_practice_proposal',
      correlationId,
      this.config.configVersion,
      now.toISOString(),
      { submission: result },
    );
  }

  async reconcileAccount(): Promise<UntrustedEnvelope<Record<string, unknown>>> {
    reconcileAccountInputSchema.parse({});
    const correlationId = this.audit.newCorrelationId('rec');
    const now = this.clock();

    const [instruments, quotes] = await Promise.all([
      this.transport.listInstruments(),
      this.transport.getPrices(),
    ]);
    const instrumentsByName = new Map(instruments.map((i) => [i.name, i]));
    const quotesByInstrument = new Map(quotes.map((q) => [q.instrument, q]));

    const result = await this.reconciliation.fullReconcile(
      correlationId,
      instrumentsByName,
      quotesByInstrument,
    );

    return wrapUntrustedToolOutput(
      'reconcile_account',
      correlationId,
      this.config.configVersion,
      now.toISOString(),
      { reconciliation: result },
    );
  }

  /**
   * Builds a Model Context Protocol server exposing read analytics and practice-only
   * proposal tools. Approval issuance is deliberately NOT registered as a tool.
   */
  createMcpServer(): McpServer {
    const server = new McpServer({
      name: 'oanda-mcp-server',
      version: this.config.configVersion,
    });

    const formatSuccess = (payload: unknown) => ({
      content: [{ type: 'text' as const, text: JSON.stringify(payload, null, 2) }],
    });

    const formatError = (err: unknown) => {
      const code = err instanceof DomainError ? err.code : 'INTERNAL_ERROR';
      const message = err instanceof Error ? err.message : String(err);
      const details = err instanceof DomainError ? err.details : {};
      return {
        isError: true,
        content: [
          {
            type: 'text' as const,
            text: JSON.stringify({ error: { code, message, details } }, null, 2),
          },
        ],
      };
    };

    server.tool(
      'list_instruments',
      'List FX instruments with precision, pip location, order bounds, and margin rates (practice-only)',
      listInstrumentsInputSchema.shape,
      async (args) => {
        try {
          return formatSuccess(await this.listInstruments(args));
        } catch (err) {
          return formatError(err);
        }
      },
    );

    server.tool(
      'get_prices',
      'Fetch bid/ask/mid FX price snapshots with spread in pips, cache freshness, and market-hours status',
      getPricesInputSchema.shape,
      async (args) => {
        try {
          return formatSuccess(await this.getPrices(args));
        } catch (err) {
          return formatError(err);
        }
      },
    );

    server.tool(
      'get_exposure',
      'Reconcile cross-currency open FX positions into account-currency (GBP) exposure, P&L, NAV, and margin',
      getExposureInputSchema.shape,
      async (args) => {
        try {
          return formatSuccess(await this.getExposure(args));
        } catch (err) {
          return formatError(err);
        }
      },
    );

    server.tool(
      'get_transactions',
      'Fetch account transaction history/deltas with automatic stream-gap detection and snapshot refresh',
      getTransactionsInputSchema.shape,
      async (args) => {
        try {
          return formatSuccess(await this.getTransactions(args));
        } catch (err) {
          return formatError(err);
        }
      },
    );

    server.tool(
      'calculate_risk',
      'Calculate exact pip value, notional, margin required, and stop-loss risk in account currency',
      calculateRiskInputSchema.shape,
      async (args) => {
        try {
          return formatSuccess(await this.calculateRisk(args));
        } catch (err) {
          return formatError(err);
        }
      },
    );

    server.tool(
      'create_practice_proposal',
      'Create an expiring PRACTICE_DEMO order proposal with pre-trade precision, exposure, and margin checks (requires out-of-band human approval)',
      createPracticeProposalInputSchema.shape,
      async (args) => {
        try {
          return formatSuccess(await this.createPracticeProposal(args));
        } catch (err) {
          return formatError(err);
        }
      },
    );

    server.tool(
      'submit_practice_proposal',
      'Submit a PRACTICE_DEMO proposal with verified out-of-band HUMAN_OPERATOR approval proof and post-trade reconciliation',
      submitPracticeProposalInputSchema.shape,
      async (args) => {
        try {
          return formatSuccess(await this.submitPracticeProposal(args));
        } catch (err) {
          return formatError(err);
        }
      },
    );

    server.tool(
      'reconcile_account',
      'Force full transaction-ledger and position exposure reconciliation from broker snapshot',
      reconcileAccountInputSchema.shape,
      async () => {
        try {
          return formatSuccess(await this.reconcileAccount());
        } catch (err) {
          return formatError(err);
        }
      },
    );

    return server;
  }
}
