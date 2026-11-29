import fs from 'node:fs';
import path from 'node:path';
import crypto from 'node:crypto';
import type { Clock } from '../domain/clock.js';
import { redactRecord } from '../security/sanitize.js';

export interface AuditEvent {
  eventId: string;
  correlationId: string;
  configVersion: string;
  timestampUtc: string;
  eventType: string;
  outcome: 'OK' | 'BLOCKED' | 'ERROR' | 'PENDING_RECONCILIATION';
  inputs?: unknown;
  details?: unknown;
}

export class AuditLogger {
  private readonly clock: Clock;
  private readonly configVersion: string;
  private readonly filePath?: string;
  private readonly entries: AuditEvent[] = [];

  public constructor(options: { clock: Clock; configVersion: string; filePath?: string }) {
    this.clock = options.clock;
    this.configVersion = options.configVersion;
    this.filePath = options.filePath;
    if (this.filePath) {
      fs.mkdirSync(path.dirname(path.resolve(this.filePath)), { recursive: true });
    }
  }

  public record(params: {
    correlationId: string;
    eventType: string;
    outcome: AuditEvent['outcome'];
    inputs?: unknown;
    details?: unknown;
  }): AuditEvent {
    const event: AuditEvent = {
      eventId: `evt_${crypto.randomUUID().slice(0, 12)}`,
      correlationId: params.correlationId,
      configVersion: this.configVersion,
      timestampUtc: this.clock.nowIso(),
      eventType: params.eventType,
      outcome: params.outcome,
      inputs: params.inputs !== undefined ? redactRecord(params.inputs) : undefined,
      details: params.details !== undefined ? redactRecord(params.details) : undefined,
    };

    this.entries.push(event);
    if (this.filePath) {
      fs.appendFileSync(path.resolve(this.filePath), `${JSON.stringify(event)}\n`, 'utf8');
    }
    return event;
  }

  public getEntries(): AuditEvent[] {
    return [...this.entries];
  }

  public findByCorrelationId(correlationId: string): AuditEvent[] {
    return this.entries.filter((e) => e.correlationId === correlationId);
  }
}
