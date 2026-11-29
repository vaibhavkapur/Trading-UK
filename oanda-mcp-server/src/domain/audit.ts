import { randomUUID } from 'node:crypto';
import { redactUnknown } from './security.js';
import type { AuditEntry, Clock } from './types.js';

export class AuditLogger {
  private readonly entries: AuditEntry[] = [];
  private readonly configVersion: string;
  private readonly clock: Clock;
  private readonly secretProvider: () => readonly string[];

  constructor(
    configVersion: string,
    clock: Clock = () => new Date(),
    secretProvider: () => readonly string[] = () => [],
  ) {
    this.configVersion = configVersion;
    this.clock = clock;
    this.secretProvider = secretProvider;
  }

  newCorrelationId(prefix = 'corr'): string {
    return `${prefix}-${randomUUID().slice(0, 12)}`;
  }

  record(
    correlationId: string,
    action: string,
    outcome: AuditEntry['outcome'],
    details: Record<string, unknown> = {},
  ): AuditEntry {
    const secrets = this.secretProvider();
    const redacted = redactUnknown(details, secrets) as Record<string, unknown>;
    const entry: AuditEntry = {
      timestampUtc: this.clock().toISOString(),
      correlationId,
      configVersion: this.configVersion,
      action,
      outcome,
      details: redacted,
    };
    this.entries.push(entry);
    return entry;
  }

  getEntries(): readonly AuditEntry[] {
    return this.entries;
  }

  findByCorrelationId(correlationId: string): AuditEntry[] {
    return this.entries.filter((e) => e.correlationId === correlationId);
  }
}
