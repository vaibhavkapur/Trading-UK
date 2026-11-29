import type { Clock } from '../domain/clock.js';
import type { QuoteTick } from '../domain/types.js';

/**
 * In-memory snapshot cache for streaming or polled IG market quotes.
 * Tracks both the market-reported timestamp and local receipt timestamp
 * so staleness checks remain conservative and auditable.
 */
export class QuoteSnapshotCache {
  private readonly snapshots = new Map<string, QuoteTick>();
  private readonly clock: Clock;
  private readonly ttlMs: number;

  public constructor(clock: Clock, ttlMs: number) {
    this.clock = clock;
    this.ttlMs = ttlMs;
  }

  public upsert(tick: Omit<QuoteTick, 'receivedAtUtc'> & { receivedAtUtc?: string }): QuoteTick {
    const stored: QuoteTick = {
      ...tick,
      receivedAtUtc: tick.receivedAtUtc ?? this.clock.nowIso(),
    };
    this.snapshots.set(tick.epic, stored);
    return stored;
  }

  public get(epic: string): QuoteTick | null {
    const tick = this.snapshots.get(epic);
    if (!tick) {
      return null;
    }
    const receivedMs = Date.parse(tick.receivedAtUtc);
    if (Number.isNaN(receivedMs)) {
      return null;
    }
    const cacheAge = this.clock.nowMs() - receivedMs;
    if (cacheAge > this.ttlMs) {
      return null;
    }
    return tick;
  }

  public getRaw(epic: string): QuoteTick | null {
    return this.snapshots.get(epic) ?? null;
  }

  public size(): number {
    return this.snapshots.size;
  }

  public clear(): void {
    this.snapshots.clear();
  }
}
