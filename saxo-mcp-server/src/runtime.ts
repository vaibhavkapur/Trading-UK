import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { Client } from '@modelcontextprotocol/sdk/client/index.js';
import { InMemoryTransport } from '@modelcontextprotocol/sdk/inMemory.js';
import type { McpServer } from '@modelcontextprotocol/sdk/server/mcp.js';
import type { Tool } from '@modelcontextprotocol/sdk/types.js';
import type { SaxoBrokerPort } from './adapters/brokerPort.js';
import { FixtureSaxoAdapter } from './adapters/fixtureAdapter.js';
import { SaxoSimHttpAdapter } from './adapters/simHttpAdapter.js';
import type { FetchLike } from './auth/simOAuth.js';
import { SimOAuthClient } from './auth/simOAuth.js';
import type { SaxoMcpConfig } from './config/schema.js';
import { loadConfigFromFile } from './config/schema.js';
import { CapabilityPolicyEngine } from './domain/policy.js';
import { ProposalStore } from './domain/proposals.js';
import type { Clock } from './domain/types.js';
import { SystemClock } from './domain/types.js';
import { createSaxoMcpServer, SERVER_NAME, SERVER_VERSION } from './mcp/server.js';
import type { AuditSink } from './observability/audit.js';
import { AuditLogger } from './observability/audit.js';
import { TrustedApprovalBridge } from './security/approvalBridge.js';
import { NetworkPolicy } from './security/networkPolicy.js';
import { SaxoMcpService } from './services/saxoService.js';

const __filename = fileURLToPath(import.meta.url);
const __dirname = dirname(__filename);
export const DEFAULT_CONFIG_PATH = resolve(__dirname, '..', 'configs', 'default.offline.json');

export interface SaxoMcpRuntime {
  config: SaxoMcpConfig;
  networkPolicy: NetworkPolicy;
  oauth: SimOAuthClient;
  policy: CapabilityPolicyEngine;
  broker: SaxoBrokerPort;
  proposals: ProposalStore;
  approvalBridge: TrustedApprovalBridge;
  audit: AuditLogger;
  service: SaxoMcpService;
  server: McpServer;
}

export interface CreateRuntimeOptions {
  configPath?: string;
  config?: SaxoMcpConfig;
  clock?: Clock;
  approvalSigningSecret?: string | Buffer;
  fetchFn?: FetchLike;
  auditSinks?: AuditSink[];
  brokerOverride?: SaxoBrokerPort;
}

export function createSaxoMcpRuntime(options: CreateRuntimeOptions = {}): SaxoMcpRuntime {
  const clock = options.clock ?? new SystemClock();
  const networkPolicy = new NetworkPolicy();
  const config =
    options.config ??
    loadConfigFromFile(options.configPath ?? DEFAULT_CONFIG_PATH, networkPolicy);

  const oauth = new SimOAuthClient({
    config: config.oauth,
    mode: config.mode === 'offline-fixture' ? 'offline-synthetic' : 'sim-oauth',
    networkPolicy,
    clock,
    fetchFn: options.fetchFn,
  });

  const broker: SaxoBrokerPort =
    options.brokerOverride ??
    (config.mode === 'offline-fixture'
      ? new FixtureSaxoAdapter({ fixturesDir: config.fixturesDir, clock })
      : new SaxoSimHttpAdapter({
          simBaseUrl: config.simBaseUrl,
          oauth,
          networkPolicy,
          fetchFn: options.fetchFn,
          clock,
        }));

  const policy = new CapabilityPolicyEngine(config);
  const proposals = new ProposalStore(clock);
  const approvalBridge = new TrustedApprovalBridge({
    signingSecret: options.approvalSigningSecret,
    clock,
  });
  const audit = new AuditLogger({
    configVersion: config.configVersion,
    clock,
    sinks: options.auditSinks,
  });

  const service = new SaxoMcpService({
    config,
    broker,
    policy,
    proposals,
    approvalBridge,
    oauth,
    audit,
    clock,
  });

  const server = createSaxoMcpServer(service);

  return {
    config,
    networkPolicy,
    oauth,
    policy,
    broker,
    proposals,
    approvalBridge,
    audit,
    service,
    server,
  };
}

export interface ToolManifest {
  server: {
    name: string;
    version: string;
    environment: 'SIM';
    liveTradingEnabled: false;
    modelSelfApprovalSupported: false;
  };
  toolCount: number;
  tools: Tool[];
}

/**
 * Connects an in-memory MCP Client to the server and extracts the canonical
 * JSON Schema manifest via the actual MCP `tools/list` protocol message.
 */
export async function buildToolManifest(
  runtime: SaxoMcpRuntime = createSaxoMcpRuntime(),
): Promise<ToolManifest> {
  const [clientTransport, serverTransport] = InMemoryTransport.createLinkedPair();
  const client = new Client({ name: 'manifest-inspector', version: '0.1.0' });

  await runtime.server.connect(serverTransport);
  await client.connect(clientTransport);
  try {
    const listed = await client.listTools();
    return {
      server: {
        name: SERVER_NAME,
        version: SERVER_VERSION,
        environment: 'SIM',
        liveTradingEnabled: false,
        modelSelfApprovalSupported: false,
      },
      toolCount: listed.tools.length,
      tools: listed.tools,
    };
  } finally {
    await client.close();
    await runtime.server.close();
  }
}
