import fs from 'node:fs';
import path from 'node:path';
import { Redactor } from '../security/redactor.js';

export type AuditOutcome = 'SUCCESS' | 'DENIED' | 'ERROR';

export interface AuditRecord {
  readonly timestampUtc: string;
  readonly correlationId: string;
  readonly configVersion: string;
  readonly actor: 'mcp_client' | 'trusted_approval_surface' | 'system';
  readonly action: string;
  readonly inputs: unknown;
  readonly outcome: AuditOutcome;
  readonly errorCode?: string;
  readonly durationMs: number;
  readonly metadata?: Record<string, unknown>;
}

export interface AuditLoggerOptions {
  readonly configVersion: string;
  readonly redactor: Redactor;
  readonly logFilePath?: string;
  readonly clock?: () => Date;
}

/**
 * Append-only redacted JSONL audit logger.
 * Every record includes correlationId, configVersion, redacted inputs, and outcome.
 */
export class AuditLogger {
  private readonly records: AuditRecord[] = [];
  private readonly configVersion: string;
  private readonly redactor: Redactor;
  private readonly logFilePath?: string;
  private readonly clock: () => Date;

  public constructor(options: AuditLoggerOptions) {
    this.configVersion = options.configVersion;
    this.redactor = options.redactor;
    this.logFilePath = options.logFilePath;
    this.clock = options.clock ?? (() => new Date());
  }

  public record(entry: Omit<AuditRecord, 'timestampUtc' | 'configVersion'>): AuditRecord {
    const redactedEntry: AuditRecord = {
      timestampUtc: this.clock().toISOString(),
      configVersion: this.configVersion,
      correlationId: entry.correlationId,
      actor: entry.actor,
      action: entry.action,
      inputs: this.redactor.redactValue(entry.inputs),
      outcome: entry.outcome,
      errorCode: entry.errorCode,
      durationMs: entry.durationMs,
      metadata: entry.metadata
        ? (this.redactor.redactValue(entry.metadata) as Record<string, unknown>)
        : undefined,
    };

    this.records.push(redactedEntry);

    if (this.logFilePath) {
      const dir = path.dirname(this.logFilePath);
      fs.mkdirSync(dir, { recursive: true });
      fs.appendFileSync(this.logFilePath, `${JSON.stringify(redactedEntry)}\n`, 'utf8');
    }

    return redactedEntry;
  }

  public getRecords(): readonly AuditRecord[] {
    return [...this.records];
  }

  public clearInMemory(): void {
    this.records.length = 0;
  }
}
