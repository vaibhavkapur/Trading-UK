import type { AuditLogger } from './audit.js';
import { computeExposureReport } from './exposure.js';
import type { QuoteCache } from './quote-cache.js';
import type { BrokerTransport } from '../transport/types.js';
import type {
  Clock,
  InstrumentSpec,
  PriceQuote,
  ReconciliationResult,
  TransactionDeltaResponse,
  TransactionRecord,
} from './types.js';

export function detectTransactionSequenceGaps(
  sinceTransactionID: string,
  transactions: readonly TransactionRecord[],
): string[] {
  const startId = BigInt(sinceTransactionID);
  const missing: string[] = [];
  let expected = startId + 1n;

  const sorted = [...transactions].sort((a, b) => {
    const ai = BigInt(a.id);
    const bi = BigInt(b.id);
    return ai < bi ? -1 : ai > bi ? 1 : 0;
  });

  for (const tx of sorted) {
    const id = BigInt(tx.id);
    if (id < expected) {
      continue; // duplicate or already seen
    }
    while (expected < id) {
      missing.push(expected.toString());
      expected += 1n;
    }
    expected = id + 1n;
  }

  return missing;
}

/**
 * Manages transaction sequence continuity, automatic snapshot refresh on stream gaps,
 * and clientOrderId reconciliation prior to any retry.
 */
export class ReconciliationService {
  private readonly transport: BrokerTransport;
  private readonly quoteCache: QuoteCache;
  private readonly audit: AuditLogger;
  private readonly clock: Clock;
  private lastKnownTransactionID: string | undefined;

  constructor(
    transport: BrokerTransport,
    quoteCache: QuoteCache,
    audit: AuditLogger,
    clock: Clock = () => new Date(),
  ) {
    this.transport = transport;
    this.quoteCache = quoteCache;
    this.audit = audit;
    this.clock = clock;
  }

  getLastKnownTransactionID(): string | undefined {
    return this.lastKnownTransactionID;
  }

  async pollTransactionsWithGapRecovery(
    sinceTransactionID: string | undefined,
    correlationId: string,
  ): Promise<TransactionDeltaResponse> {
    const effectiveSince = sinceTransactionID ?? this.lastKnownTransactionID ?? '0';
    const rawDelta = await this.transport.getTransactionsSince(effectiveSince);

    const missingIds =
      effectiveSince === '0'
        ? []
        : detectTransactionSequenceGaps(effectiveSince, rawDelta.transactions);

    if (missingIds.length === 0) {
      this.lastKnownTransactionID = rawDelta.lastTransactionID;
      this.audit.record(correlationId, 'transactions.poll', 'OK', {
        sinceTransactionID: effectiveSince,
        lastTransactionID: rawDelta.lastTransactionID,
        count: rawDelta.transactions.length,
        gapDetected: false,
      });
      return {
        ...rawDelta,
        gapDetected: false,
        missingTransactionIDs: [],
        snapshotRefreshed: false,
      };
    }

    // Gap detected: trigger mandatory snapshot + full transaction ledger refresh
    this.audit.record(correlationId, 'transactions.gap_detected', 'WARNING', {
      sinceTransactionID: effectiveSince,
      missingTransactionIDs: missingIds,
      action: 'triggering_snapshot_refresh',
    });

    const [refreshedAccount, fullTransactions] = await Promise.all([
      this.transport.getAccountSnapshot(),
      this.transport.getAllTransactions(),
    ]);

    const recoveredSince = fullTransactions.filter((tx) => BigInt(tx.id) > BigInt(effectiveSince));
    this.lastKnownTransactionID = refreshedAccount.lastTransactionID;

    this.audit.record(correlationId, 'transactions.snapshot_refreshed', 'OK', {
      sinceTransactionID: effectiveSince,
      refreshedLastTransactionID: refreshedAccount.lastTransactionID,
      recoveredCount: recoveredSince.length,
      missingTransactionIDs: missingIds,
    });

    return {
      accountId: refreshedAccount.accountId,
      sinceTransactionID: effectiveSince,
      lastTransactionID: refreshedAccount.lastTransactionID,
      transactions: recoveredSince,
      gapDetected: true,
      missingTransactionIDs: missingIds,
      snapshotRefreshed: true,
      refreshedAccount,
    };
  }

  async findOrderByClientOrderId(clientOrderId: string): Promise<TransactionRecord | undefined> {
    const all = await this.transport.getAllTransactions();
    return all.find(
      (tx) =>
        tx.clientOrderId === clientOrderId &&
        (tx.type === 'ORDER_FILL' || tx.type === 'MARKET_ORDER' || tx.type === 'LIMIT_ORDER'),
    );
  }

  async fullReconcile(
    correlationId: string,
    instrumentsByName: ReadonlyMap<string, InstrumentSpec>,
    quotesByInstrument: ReadonlyMap<string, PriceQuote>,
  ): Promise<ReconciliationResult> {
    const previousLastTransactionID = this.lastKnownTransactionID ?? '0';
    const delta = await this.pollTransactionsWithGapRecovery(
      previousLastTransactionID === '0' ? undefined : previousLastTransactionID,
      correlationId,
    );

    const account = delta.refreshedAccount ?? (await this.transport.getAccountSnapshot());
    const allTransactions = await this.transport.getAllTransactions();
    this.lastKnownTransactionID = account.lastTransactionID;

    // Refresh cache with current quotes provided
    this.quoteCache.putMany([...quotesByInstrument.values()]);

    const exposure = computeExposureReport(
      account,
      instrumentsByName,
      quotesByInstrument,
      this.clock().toISOString(),
    );

    const matchedClientOrderIds = allTransactions
      .map((t) => t.clientOrderId)
      .filter((id): id is string => Boolean(id));

    this.audit.record(correlationId, 'account.reconcile', 'OK', {
      previousLastTransactionID,
      refreshedLastTransactionID: account.lastTransactionID,
      gapDetected: delta.gapDetected,
      reconciled: exposure.reconciliation.reconciled,
    });

    return {
      correlationId,
      timestampUtc: this.clock().toISOString(),
      previousLastTransactionID,
      refreshedLastTransactionID: account.lastTransactionID,
      gapDetected: delta.gapDetected,
      missingTransactionIDs: delta.missingTransactionIDs,
      recoveredTransactions: delta.transactions,
      matchedClientOrderIds: [...new Set(matchedClientOrderIds)],
      exposure,
    };
  }
}
