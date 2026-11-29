import { randomBytes } from 'node:crypto';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { StdioServerTransport } from '@modelcontextprotocol/sdk/server/stdio.js';
import { loadServerConfig } from './config.js';
import { HumanApprovalAuthority, PracticeTokenAdapter } from './domain/security.js';
import { OandaMcpApplication } from './mcp/server.js';
import { FixtureTransport } from './transport/fixture-transport.js';
import { OandaPracticeHttpTransport } from './transport/oanda-practice-http.js';
import type { BrokerTransport } from './transport/types.js';

export { loadServerConfig, validateServerConfig } from './config.js';
export { Decimal } from './domain/decimal.js';
export { computeExposureReport } from './domain/exposure.js';
export { calculateFxRisk, resolveFxConversionRate, validateOrderUnits, validatePricePrecision } from './domain/fx-calculator.js';
export { evaluateFxMarketStatus } from './domain/market-hours.js';
export { PracticeProposalService } from './domain/proposals.js';
export { QuoteCache, normalizeQuote } from './domain/quote-cache.js';
export { ReconciliationService, detectTransactionSequenceGaps } from './domain/reconciliation.js';
export {
  HumanApprovalAuthority,
  PracticeTokenAdapter,
  assertPracticeUrl,
  computeProposalHash,
  redactSecrets,
  sanitizeUntrustedText,
  wrapUntrustedToolOutput,
} from './domain/security.js';
export * from './domain/types.js';
export { OandaMcpApplication } from './mcp/server.js';
export * from './mcp/schemas.js';
export { FixtureTransport } from './transport/fixture-transport.js';
export { OandaPracticeHttpTransport } from './transport/oanda-practice-http.js';

export function buildApplicationFromConfig(configPath: string): OandaMcpApplication {
  const config = loadServerConfig(configPath);
  const projectRoot = resolve(dirname(configPath), '..');
  const tokenAdapter = new PracticeTokenAdapter('OANDA_PRACTICE_TOKEN');

  let transport: BrokerTransport;
  if (config.mode === 'practice-http') {
    transport = new OandaPracticeHttpTransport({
      restBaseUrl: config.restBaseUrl,
      streamBaseUrl: config.streamBaseUrl,
      accountId: config.accountId,
      tokenAdapter,
      quoteMaxAgeMs: config.quoteMaxAgeMs,
    });
  } else {
    transport = new FixtureTransport({
      fixtureDir: resolve(projectRoot, config.fixtureDir),
      quoteMaxAgeMs: config.quoteMaxAgeMs,
    });
  }

  // Approval secret lives strictly outside MCP tools; generated ephemerally if not provided via env
  const approvalSecret =
    process.env['OANDA_APPROVAL_HMAC_SECRET'] ?? randomBytes(32).toString('hex');
  const approvalAuthority = new HumanApprovalAuthority(approvalSecret);

  return new OandaMcpApplication({
    config,
    transport,
    approvalAuthority,
    tokenAdapter,
  });
}

async function main(): Promise<void> {
  const currentDir = dirname(fileURLToPath(import.meta.url));
  const defaultConfigPath = resolve(currentDir, '..', 'configs', 'practice.example.json');
  const configPath = process.env['OANDA_MCP_CONFIG'] ?? defaultConfigPath;

  const app = buildApplicationFromConfig(configPath);
  const server = app.createMcpServer();
  const stdio = new StdioServerTransport();
  await server.connect(stdio);
}

const isEntrypoint =
  process.argv[1] !== undefined &&
  resolve(process.argv[1]) === fileURLToPath(import.meta.url);

if (isEntrypoint) {
  main().catch((err) => {
    const message = err instanceof Error ? err.message : String(err);
    process.stderr.write(`oanda-mcp-server startup error: ${message}\n`);
    process.exit(1);
  });
}
