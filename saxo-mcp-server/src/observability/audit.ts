import { randomUUID } from 'node:crypto';
import type { Clock } from '../domain/types.js';
import { SystemClock } from '../domain/types.js';
import { redactSensitiveData } from '../security/redaction.js';

export type AuditOutcome = 'SUCCESS' | 'DENIED' | 'ERROR' | 'UNAVAILABLE' | 'RECONCILIATION_REQUIRED';

export interface AuditRecord {
  correlationId: string;
  timestampUtc: string;
  configVersion: string;
  action: string;
  outcome: AuditOutcome;
  durationMs: number;
  input: Record<string, unknown>;
  summary?: Record<string, unknown>;
  errorCode?: string;
  errorMessage?: string;
}

export interface AuditSink {
  write(record: AuditRecord): void;
}

export class AuditLogger {
  private readonly records: AuditRecord[] = [];
  private readonly configVersion: string;
  private readonly clock: Clock;
  private readonly sinks: AuditSink[];

  public constructor(options: {
    configVersion: string;
    clock?: Clock;
    sinks?: AuditSink[];
  }) {
    this.configVersion = options.configVersion;
    this.clock = options.clock ?? new SystemClock();
    this.sinks = options.sinks ?? [];
  }

  public generateCorrelationId(prefix = 'saxo'): string {
    return `${prefix}-${randomUUID()}`;
  }

  public record(params: {
    correlationId: string;
    action: string;
    outcome: AuditOutcome;
    durationMs: number;
    input: Record<string, unknown>;
    summary?: Record<string, unknown>;
    errorCode?: string;
    errorMessage?: string;
  }): AuditRecord {
    const entry: AuditRecord = {
      correlationId: params.correlationId,
      timestampUtc: this.clock.now().toISOString(),
      configVersion: this.configVersion,
      action: params.action,
      outcome: params.outcome,
      durationMs: Math.max(0, Math.round(params.durationMs)),
      input: redactSensitiveData(params.input),
      ...(params.summary ? { summary: redactSensitiveData(params.summary) } : {}),
      ...(params.errorCode ? { errorCode: params.errorCode } : {}),
      ...(params.errorMessage
        ? { errorMessage: redactSensitiveData(params.errorMessage) }
        : {}),
    };

    this.records.push(entry);
    for (const sink of this.sinks) {
      sink.write(entry);
    }
    return entry;
  }

  public getRecords(): readonly AuditRecord[] {
    return this.records;
  }

  public getByCorrelationId(correlationId: string): AuditRecord[] {
    return this.records.filter((r) => r.correlationId === correlationId);
  }

  public clear(): void {
    this.records.length = 0;
  }
}
