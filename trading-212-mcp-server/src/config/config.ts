import fs from 'node:fs';
import path from 'node:path';
import { z } from 'zod';
import { QUANTITY_SCALE, MONEY_SCALE, ScaledDecimal } from '../domain/decimal.js';

export const ALLOWED_DEMO_BASE_URL = 'https://demo.trading212.com';

const decimalStringSchema = (scale: number, fieldName: string) =>
  z.string().refine(
    (val) => {
      try {
        const parsed = ScaledDecimal.parse(val, scale);
        return parsed.isPositive();
      } catch {
        return false;
      }
    },
    { message: `${fieldName} must be a positive decimal string` },
  );

export const serverConfigSchema = z.object({
  configVersion: z.string().min(1),
  mode: z.enum(['offline_fixture', 'external_demo']).default('offline_fixture'),
  transport: z.object({
    baseUrl: z
      .string()
      .url()
      .refine(
        (raw) => {
          const parsed = new URL(raw);
          const normalized = `${parsed.protocol}//${parsed.host}`.toLowerCase();
          return normalized === ALLOWED_DEMO_BASE_URL && (parsed.pathname === '/' || parsed.pathname === '');
        },
        {
          message:
            'Only the Trading 212 demo host (https://demo.trading212.com) is allowed. Live endpoints are strictly prohibited.',
        },
      ),
    fixturesDir: z.string().min(1),
    requestTimeoutMs: z.number().int().min(500).max(60_000).default(5000),
    allowExternalDemo: z.boolean().default(false),
  }),
  account: z.object({
    allowedAccountTypesForExecution: z
      .array(z.enum(['DEMO_INVEST']))
      .min(1)
      .default(['DEMO_INVEST']),
    defaultCurrency: z.literal('GBP').default('GBP'),
    marketTimezone: z.string().min(1).default('Europe/London'),
  }),
  limits: z.object({
    maxOrderQuantity: decimalStringSchema(QUANTITY_SCALE, 'maxOrderQuantity'),
    maxOrderNotionalGbp: decimalStringSchema(MONEY_SCALE, 'maxOrderNotionalGbp'),
    minOrderQuantity: decimalStringSchema(QUANTITY_SCALE, 'minOrderQuantity'),
    proposalTtlSeconds: z.number().int().min(10).max(3600).default(300),
    maxDataAgeSeconds: z.number().int().min(5).max(3600).default(300),
    allowedOrderTypes: z
      .array(z.enum(['MARKET', 'LIMIT', 'STOP', 'STOP_LIMIT']))
      .min(1)
      .default(['MARKET', 'LIMIT', 'STOP', 'STOP_LIMIT']),
    allowFractionalOnLimitOrders: z.boolean().default(false),
  }),
  quota: z.object({
    safetyBufferRequests: z.number().int().min(0).max(5).default(0),
    minPollIntervalMs: z.number().int().min(500).max(60_000).default(2000),
  }),
  audit: z.object({
    logFilePath: z.string().optional(),
  }),
});

export type ServerConfig = z.infer<typeof serverConfigSchema>;

export function loadConfig(configPath?: string, env: NodeJS.ProcessEnv = process.env): ServerConfig {
  const resolvedPath = path.resolve(
    configPath ?? env.T212_MCP_CONFIG ?? path.join(process.cwd(), 'configs/default.config.json'),
  );
  const rawJson = fs.readFileSync(resolvedPath, 'utf8');
  const parsedJson = JSON.parse(rawJson) as Record<string, unknown>;

  // Allow safe mode override via env var, while never allowing live URLs
  if (env.T212_MCP_MODE === 'offline_fixture' || env.T212_MCP_MODE === 'external_demo') {
    parsedJson.mode = env.T212_MCP_MODE;
  }

  const config = serverConfigSchema.parse(parsedJson);

  if (config.mode === 'external_demo' && !config.transport.allowExternalDemo) {
    throw new Error(
      'External demo mode requested, but transport.allowExternalDemo is false in configuration.',
    );
  }

  const baseDir = path.dirname(resolvedPath);
  const projectRoot = path.basename(baseDir) === 'configs' ? path.dirname(baseDir) : baseDir;

  return {
    ...config,
    transport: {
      ...config.transport,
      fixturesDir: path.isAbsolute(config.transport.fixturesDir)
        ? config.transport.fixturesDir
        : path.resolve(projectRoot, config.transport.fixturesDir),
    },
    audit: {
      ...config.audit,
      logFilePath: config.audit.logFilePath
        ? path.isAbsolute(config.audit.logFilePath)
          ? config.audit.logFilePath
          : path.resolve(projectRoot, config.audit.logFilePath)
        : undefined,
    },
  };
}
