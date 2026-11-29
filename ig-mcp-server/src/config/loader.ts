import fs from 'node:fs';
import path from 'node:path';
import { z } from 'zod';
import { Decimal } from '../domain/decimal.js';
import { assertDemoOnlyBaseUrl } from '../security/sanitize.js';

const decimalStr = z.string().refine(
  (val) => {
    try {
      Decimal.parse(val);
      return true;
    } catch {
      return false;
    }
  },
  { message: 'Must be a valid decimal string' },
);

const positiveDecimalStr = decimalStr.refine((val) => Decimal.parse(val).isPositive(), {
  message: 'Must be a positive decimal string',
});

const nonNegativeDecimalStr = decimalStr.refine((val) => Decimal.parse(val).gte(Decimal.ZERO), {
  message: 'Must be a non-negative decimal string',
});

const demoRestSchema = z
  .object({
    baseUrl: z.string().url(),
    apiKeyEnvVar: z.string().min(1).default('IG_DEMO_API_KEY'),
    identifierEnvVar: z.string().min(1).default('IG_DEMO_IDENTIFIER'),
    passwordEnvVar: z.string().min(1).default('IG_DEMO_PASSWORD'),
    accountIdEnvVar: z.string().min(1).default('IG_DEMO_ACCOUNT_ID'),
    requestTimeoutMs: z.number().int().min(500).max(60_000).default(10_000),
    maxRequestsPerMinute: z.number().int().min(1).max(60).default(25),
  })
  .strict()
  .superRefine((val, ctx) => {
    try {
      assertDemoOnlyBaseUrl(val.baseUrl);
    } catch (err) {
      ctx.addIssue({
        code: z.ZodIssueCode.custom,
        path: ['baseUrl'],
        message: err instanceof Error ? err.message : String(err),
      });
    }
    for (const [field, envName] of [
      ['apiKeyEnvVar', val.apiKeyEnvVar],
      ['identifierEnvVar', val.identifierEnvVar],
      ['passwordEnvVar', val.passwordEnvVar],
      ['accountIdEnvVar', val.accountIdEnvVar],
    ] as const) {
      if (/live/i.test(envName)) {
        ctx.addIssue({
          code: z.ZodIssueCode.custom,
          path: [field],
          message: `SAFETY BLOCK: Environment variable name "${envName}" appears to reference live credentials.`,
        });
      }
    }
  });

export const AppConfigSchema = z
  .object({
    configVersion: z.string().min(1),
    mode: z.enum(['offline', 'demo-rest']),
    accountCurrency: z.enum(['GBP', 'EUR', 'USD']).default('GBP'),
    timezone: z.string().min(1).default('Europe/London'),
    fixturesDir: z.string().default('fixtures'),
    auditLogPath: z.string().default('artifacts/audit.jsonl'),
    demoRest: demoRestSchema.optional(),
    quoteFreshness: z.object({
      maxQuoteAgeMs: z.number().int().min(500).max(300_000),
      maxFutureSkewMs: z.number().int().min(0).max(30_000).default(2000),
      staleWarningMs: z.number().int().min(100).max(300_000),
    }),
    riskPolicy: z.object({
      requireStopLoss: z.boolean().default(true),
      allowGuaranteedStop: z.boolean().default(true),
      minStopDistanceBufferPoints: nonNegativeDecimalStr.default('0'),
      maxPositionSize: positiveDecimalStr,
      maxRiskPerTradeGbp: positiveDecimalStr,
      maxSinglePositionExposureGbp: positiveDecimalStr,
      maxTotalExposureGbp: positiveDecimalStr,
      maxMarginUtilizationPct: positiveDecimalStr,
      proposalTtlSeconds: z.number().int().min(10).max(900).default(120),
    }),
    streaming: z
      .object({
        enabled: z.boolean().default(false),
        provider: z.enum(['none', 'offline-replay', 'lightstreamer-demo']).default('none'),
        snapshotTtlMs: z.number().int().min(500).max(300_000).default(15_000),
      })
      .default({ enabled: false, provider: 'none', snapshotTtlMs: 15_000 }),
  })
  .strict()
  .superRefine((cfg, ctx) => {
    if (cfg.mode === 'demo-rest' && !cfg.demoRest) {
      ctx.addIssue({
        code: z.ZodIssueCode.custom,
        path: ['demoRest'],
        message: 'demoRest configuration section is required when mode is "demo-rest".',
      });
    }
    if (cfg.quoteFreshness.staleWarningMs > cfg.quoteFreshness.maxQuoteAgeMs) {
      ctx.addIssue({
        code: z.ZodIssueCode.custom,
        path: ['quoteFreshness', 'staleWarningMs'],
        message: 'staleWarningMs cannot exceed maxQuoteAgeMs.',
      });
    }
  });

export type AppConfig = z.infer<typeof AppConfigSchema>;

export function parseConfig(raw: unknown): AppConfig {
  return AppConfigSchema.parse(raw);
}

export function loadConfigFile(configPath: string): AppConfig {
  const resolved = path.resolve(configPath);
  const content = fs.readFileSync(resolved, 'utf8');
  const parsedJson = JSON.parse(content) as unknown;
  return parseConfig(parsedJson);
}
