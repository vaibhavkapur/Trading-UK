import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { z } from 'zod';
import { Decimal } from './domain/decimal.js';
import { assertPracticeUrl } from './domain/security.js';
import { DomainError, type ServerConfig } from './domain/types.js';

const positiveDecimalString = z.string().refine(
  (val) => {
    try {
      return Decimal.parse(val).isPositive();
    } catch {
      return false;
    }
  },
  { message: 'Must be a positive decimal string' },
);

const riskLimitsSchema = z
  .object({
    maxSingleOrderNotionalGbp: positiveDecimalString,
    maxGrossExposureGbp: positiveDecimalString,
    maxNetCurrencyExposureGbp: positiveDecimalString,
    maxMarginUtilizationPct: positiveDecimalString,
    maxRiskPerTradePct: positiveDecimalString,
    maxSpreadPips: positiveDecimalString,
  })
  .strict();

export const serverConfigSchema = z
  .object({
    configVersion: z.string().min(1),
    mode: z.enum(['fixture', 'practice-http']),
    environment: z.literal('practice'),
    restBaseUrl: z.string().url(),
    streamBaseUrl: z.string().url(),
    accountId: z.string().min(3),
    accountCurrency: z.string().regex(/^[A-Z]{3}$/),
    quoteMaxAgeMs: z.number().int().positive().max(300_000),
    proposalTtlMs: z.number().int().positive().max(3_600_000),
    fixtureDir: z.string().min(1),
    riskLimits: riskLimitsSchema,
  })
  .strict();

export function validateServerConfig(raw: unknown): ServerConfig {
  const parsed = serverConfigSchema.safeParse(raw);
  if (!parsed.success) {
    throw new DomainError(
      'CONFIG_VALIDATION_ERROR',
      `Invalid server configuration: ${parsed.error.issues.map((i) => `${i.path.join('.')}: ${i.message}`).join('; ')}`,
      { issues: parsed.error.issues },
    );
  }

  assertPracticeUrl(parsed.data.restBaseUrl, 'rest');
  assertPracticeUrl(parsed.data.streamBaseUrl, 'stream');

  return parsed.data;
}

export function loadServerConfig(configPath: string): ServerConfig {
  const absolutePath = resolve(configPath);
  const content = readFileSync(absolutePath, 'utf8');
  let raw: unknown;
  try {
    raw = JSON.parse(content);
  } catch (err) {
    throw new DomainError(
      'CONFIG_VALIDATION_ERROR',
      `Failed to parse JSON config at ${absolutePath}`,
      { cause: err instanceof Error ? err.message : String(err) },
    );
  }
  return validateServerConfig(raw);
}
