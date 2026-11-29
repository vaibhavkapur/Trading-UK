import path from 'node:path';
import type { IgBrokerAdapter } from './adapters/broker.js';
import { IgDemoRestAdapter } from './adapters/igDemoRestAdapter.js';
import { OfflineReplayStreamingBridge } from './adapters/lightstreamerBridge.js';
import { OfflineIgBrokerAdapter } from './adapters/offlineAdapter.js';
import { QuoteSnapshotCache } from './adapters/snapshotCache.js';
import type { AppConfig } from './config/loader.js';
import { SystemClock, type Clock } from './domain/clock.js';
import { TrustedApprovalAuthority } from './domain/approval.js';
import { AuditLogger } from './observability/audit.js';
import { DemoProposalService } from './services/proposalService.js';

export interface IgMcpRuntime {
  config: AppConfig;
  clock: Clock;
  snapshotCache: QuoteSnapshotCache;
  streamingBridge?: OfflineReplayStreamingBridge;
  broker: IgBrokerAdapter;
  offlineAdapter?: OfflineIgBrokerAdapter;
  approvalAuthority: TrustedApprovalAuthority;
  audit: AuditLogger;
  proposalService: DemoProposalService;
}

export interface CreateRuntimeOptions {
  config: AppConfig;
  baseDir?: string;
  clock?: Clock;
  approvalSigningKeyHex?: string;
  disableAuditFile?: boolean;
  fetchImpl?: typeof fetch;
  env?: NodeJS.ProcessEnv;
}

export function createIgMcpRuntime(options: CreateRuntimeOptions): IgMcpRuntime {
  const baseDir = options.baseDir ?? process.cwd();
  const clock = options.clock ?? new SystemClock();
  const snapshotCache = new QuoteSnapshotCache(clock, options.config.streaming.snapshotTtlMs);

  let streamingBridge: OfflineReplayStreamingBridge | undefined;
  if (options.config.streaming.enabled && options.config.streaming.provider === 'offline-replay') {
    streamingBridge = new OfflineReplayStreamingBridge(snapshotCache, clock);
  }

  let broker: IgBrokerAdapter;
  let offlineAdapter: OfflineIgBrokerAdapter | undefined;

  if (options.config.mode === 'offline') {
    const fixturesDir = path.resolve(baseDir, options.config.fixturesDir);
    offlineAdapter = new OfflineIgBrokerAdapter({
      fixturesDir,
      config: options.config,
      clock,
      snapshotCache,
    });
    broker = offlineAdapter;
  } else {
    broker = new IgDemoRestAdapter({
      config: options.config,
      clock,
      snapshotCache,
      fetchImpl: options.fetchImpl,
      env: options.env,
    });
  }

  const approvalAuthority = new TrustedApprovalAuthority(clock, options.approvalSigningKeyHex);
  const auditFilePath = options.disableAuditFile
    ? undefined
    : path.resolve(baseDir, options.config.auditLogPath);
  const audit = new AuditLogger({
    clock,
    configVersion: options.config.configVersion,
    filePath: auditFilePath,
  });

  const proposalService = new DemoProposalService({
    broker,
    config: options.config,
    clock,
    approvalAuthority,
    audit,
  });

  return {
    config: options.config,
    clock,
    snapshotCache,
    streamingBridge,
    broker,
    offlineAdapter,
    approvalAuthority,
    audit,
    proposalService,
  };
}
