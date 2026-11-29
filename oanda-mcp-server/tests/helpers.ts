import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { loadServerConfig } from '../src/config.js';
import { HumanApprovalAuthority, PracticeTokenAdapter } from '../src/domain/security.js';
import type { ServerConfig } from '../src/domain/types.js';
import { OandaMcpApplication } from '../src/mcp/server.js';
import { FixtureTransport } from '../src/transport/fixture-transport.js';

export const PROJECT_ROOT = resolve(dirname(fileURLToPath(import.meta.url)), '..');
export const DEFAULT_CONFIG_PATH = resolve(PROJECT_ROOT, 'configs', 'practice.example.json');
export const FIXTURE_DIR = resolve(PROJECT_ROOT, 'fixtures');
export const DEFAULT_OPEN_TIME = new Date('2026-11-26T10:30:00.000Z');
export const TEST_APPROVAL_SECRET = 'test-only-out-of-band-human-approval-hmac-key-2026';

export interface TestHarness {
  config: ServerConfig;
  transport: FixtureTransport;
  approvalAuthority: HumanApprovalAuthority;
  tokenAdapter: PracticeTokenAdapter;
  app: OandaMcpApplication;
  now: Date;
  setNow(next: Date | string): void;
  advanceMs(ms: number): void;
}

export function createTestHarness(options?: {
  now?: Date | string;
  configOverrides?: Partial<ServerConfig>;
  env?: Record<string, string | undefined>;
}): TestHarness {
  let currentNow =
    options?.now !== undefined
      ? typeof options.now === 'string'
        ? new Date(options.now)
        : new Date(options.now.getTime())
      : new Date(DEFAULT_OPEN_TIME.getTime());

  const clock = () => new Date(currentNow.getTime());
  const baseConfig = loadServerConfig(DEFAULT_CONFIG_PATH);
  const config: ServerConfig = {
    ...baseConfig,
    ...(options?.configOverrides ?? {}),
    riskLimits: {
      ...baseConfig.riskLimits,
      ...(options?.configOverrides?.riskLimits ?? {}),
    },
  };

  const transport = new FixtureTransport({
    fixtureDir: FIXTURE_DIR,
    quoteMaxAgeMs: config.quoteMaxAgeMs,
    clock,
  });

  const approvalAuthority = new HumanApprovalAuthority(TEST_APPROVAL_SECRET);
  const tokenAdapter = new PracticeTokenAdapter('OANDA_PRACTICE_TOKEN', options?.env ?? {});
  const app = new OandaMcpApplication({
    config,
    transport,
    approvalAuthority,
    tokenAdapter,
    clock,
  });

  return {
    config,
    transport,
    approvalAuthority,
    tokenAdapter,
    app,
    get now() {
      return new Date(currentNow.getTime());
    },
    setNow(next: Date | string) {
      currentNow = typeof next === 'string' ? new Date(next) : new Date(next.getTime());
    },
    advanceMs(ms: number) {
      currentNow = new Date(currentNow.getTime() + ms);
    },
  };
}
