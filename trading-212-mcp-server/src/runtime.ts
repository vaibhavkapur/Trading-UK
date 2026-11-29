import path from 'node:path';
import {
  ApprovalStore,
  FileProposalStore,
  InMemoryProposalStore,
  TrustedApprovalAuthority,
} from './approval/authority.js';
import { AuditLogger } from './audit/auditLogger.js';
import { loadConfig, ServerConfig } from './config/config.js';
import { Trading212Service } from './domain/service.js';
import { QuotaManager } from './quota/quotaManager.js';
import { Redactor } from './security/redactor.js';
import { SecretStore } from './security/secretStore.js';
import { FixtureFaultInjection, FixtureTransport } from './transport/fixtureTransport.js';
import { FetchLike, HttpTrading212Transport } from './transport/httpTransport.js';
import { Trading212Transport } from './transport/types.js';

export interface Trading212Runtime {
  readonly config: ServerConfig;
  readonly redactor: Redactor;
  readonly secretStore: SecretStore;
  readonly auditLogger: AuditLogger;
  readonly quotaManager: QuotaManager;
  readonly transport: Trading212Transport;
  readonly proposalStore: ApprovalStore;
  readonly approvalAuthority: TrustedApprovalAuthority;
  readonly service: Trading212Service;
  readonly clock: () => Date;
}

export interface CreateRuntimeOptions {
  readonly config?: ServerConfig;
  readonly configPath?: string;
  readonly env?: NodeJS.ProcessEnv;
  readonly secretOverrides?: {
    T212_DEMO_API_KEY?: string;
    T212_APPROVAL_SIGNING_SECRET?: string;
  };
  readonly clock?: () => Date;
  readonly faultInjection?: FixtureFaultInjection;
  readonly fetchImpl?: FetchLike;
  readonly proposalStorePath?: string;
  readonly disableAuditFile?: boolean;
}

export function createRuntime(options: CreateRuntimeOptions = {}): Trading212Runtime {
  const clock = options.clock ?? (() => new Date());
  const config = options.config ?? loadConfig(options.configPath, options.env);
  const redactor = new Redactor();
  const secretStore = new SecretStore({
    env: options.env,
    overrides: options.secretOverrides,
    redactor,
  });

  const auditLogger = new AuditLogger({
    configVersion: config.configVersion,
    redactor,
    logFilePath: options.disableAuditFile ? undefined : config.audit.logFilePath,
    clock,
  });

  const quotaManager = new QuotaManager({
    clock,
    safetyBufferRequests: config.quota.safetyBufferRequests,
    minPollIntervalMs: config.quota.minPollIntervalMs,
  });

  const transport: Trading212Transport =
    config.mode === 'external_demo'
      ? new HttpTrading212Transport({
          baseUrl: config.transport.baseUrl,
          timeoutMs: config.transport.requestTimeoutMs,
          secretStore,
          quotaManager,
          fetchImpl: options.fetchImpl,
          clock,
        })
      : new FixtureTransport({
          fixturesDir: config.transport.fixturesDir,
          quotaManager,
          redactor,
          clock,
          faultInjection: options.faultInjection,
        });

  const proposalStore: ApprovalStore = options.proposalStorePath
    ? new FileProposalStore(path.resolve(options.proposalStorePath))
    : new InMemoryProposalStore();

  const approvalAuthority = new TrustedApprovalAuthority(secretStore, clock);

  const service = new Trading212Service({
    config,
    transport,
    quotaManager,
    approvalAuthority,
    auditLogger,
    proposalStore,
    clock,
  });

  return {
    config,
    redactor,
    secretStore,
    auditLogger,
    quotaManager,
    transport,
    proposalStore,
    approvalAuthority,
    service,
    clock,
  };
}
