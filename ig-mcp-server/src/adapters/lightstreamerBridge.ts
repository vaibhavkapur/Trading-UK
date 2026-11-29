import type { Clock } from '../domain/clock.js';
import type { MarketStatus, QuoteTick } from '../domain/types.js';
import type { QuoteSnapshotCache } from './snapshotCache.js';

export interface StreamingBridge {
  readonly providerName: string;
  subscribe(epic: string): void;
  unsubscribe(epic: string): void;
  listSubscriptions(): string[];
  close(): void;
}

export interface StreamUpdateFrame {
  epic: string;
  bid: string;
  offer: string;
  marketStatus: MarketStatus;
  marketUpdateTimeUtc: string;
}

/**
 * Lightstreamer-compatible bridge abstraction for feeding live demo or
 * offline-replayed tick updates into QuoteSnapshotCache without coupling
 * domain logic to any external Lightstreamer client transport.
 */
export class OfflineReplayStreamingBridge implements StreamingBridge {
  public readonly providerName = 'offline-replay';
  private readonly subscriptions = new Set<string>();
  private readonly cache: QuoteSnapshotCache;
  private readonly clock: Clock;

  public constructor(cache: QuoteSnapshotCache, clock: Clock) {
    this.cache = cache;
    this.clock = clock;
  }

  public subscribe(epic: string): void {
    this.subscriptions.add(epic);
  }

  public unsubscribe(epic: string): void {
    this.subscriptions.delete(epic);
  }

  public listSubscriptions(): string[] {
    return [...this.subscriptions];
  }

  /**
   * Simulates receiving a Lightstreamer MERGE update for a subscribed EPIC.
   */
  public ingestFrame(frame: StreamUpdateFrame): QuoteTick | null {
    if (!this.subscriptions.has(frame.epic)) {
      return null;
    }
    return this.cache.upsert({
      epic: frame.epic,
      bid: frame.bid,
      offer: frame.offer,
      marketStatus: frame.marketStatus,
      marketUpdateTimeUtc: frame.marketUpdateTimeUtc,
      receivedAtUtc: this.clock.nowIso(),
      source: 'STREAM_CACHE',
    });
  }

  public close(): void {
    this.subscriptions.clear();
  }
}
