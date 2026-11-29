import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { z } from 'zod';
import { ConfigurationError } from '../domain/errors.js';
import {
  AssetTypeSchema,
  EnvironmentSchema,
  OrderTypeSchema,
  PositiveDecimalStringSchema,
} from '../domain/types.js';
import { NetworkPolicy } from '../security/networkPolicy.js';

export const OperationNameSchema = z.enum([
  'search_instruments',
  'get_account',
  'get_positions',
  'get_quote',
  'propose_order',
  'submit_approved_order',
]);
export type OperationName = z.infer<typeof OperationNameSchema>;

export const PerAssetOverrideSchema = z.object({
  allowDemoOrderSubmission: z.boolean().optional(),
  maxOrderNotionalGbp: PositiveDecimalStringSchema.optional(),
  maxOrderQuantity: PositiveDecimalStringSchema.optional(),
  reason: z.string().optional(),
});
export type PerAssetOverride = z.infer<typeof PerAssetOverrideSchema>;

export const AccountPolicySchema = z.object({
  accountKey: z.string().min(1),
  enabled: z.boolean().default(true),
  allowedAssetTypes: z.array(AssetTypeSchema).min(1),
  allowedOperations: z.array(OperationNameSchema).min(1),
  allowedOrderTypes: z.array(OrderTypeSchema).default(['Market', 'Limit']),
  allowedCurrencies: z.array(z.string().length(3)).min(1),
  maxOrderNotionalGbp: PositiveDecimalStringSchema,
  maxOrderQuantityByAssetType: z.record(AssetTypeSchema, PositiveDecimalStringSchema),
  maxOpenPositions: z.number().int().positive(),
  perAssetOverrides: z.record(AssetTypeSchema, PerAssetOverrideSchema).optional(),
});
export type AccountPolicy = z.infer<typeof AccountPolicySchema>;

export const ProposalPolicySchema = z.object({
  defaultTtlSeconds: z.number().int().positive().default(300),
  maxTtlSeconds: z.number().int().positive().default(900),
  maxQuoteAgeSeconds: z.number().int().positive().default(120),
  requireFreshQuoteForMarketOrders: z.boolean().default(true),
  allowExecutionWithoutApproval: z.literal(false).default(false),
});
export type ProposalPolicy = z.infer<typeof ProposalPolicySchema>;

export const OAuthConfigSchema = z.object({
  authorizationEndpoint: z.string().url(),
  tokenEndpoint: z.string().url(),
  redirectUri: z.string().url(),
  clientId: z.string().min(1).optional(),
  clientIdEnvVar: z.string().min(1).optional(),
  clientSecretEnvVar: z.string().min(1).optional(),
  accessTokenEnvVar: z.string().min(1).optional(),
  refreshTokenEnvVar: z.string().min(1).optional(),
  tokenExpirySkewSeconds: z.number().int().nonnegative().default(60),
});
export type OAuthConfig = z.infer<typeof OAuthConfigSchema>;

export const SaxoMcpConfigSchema = z.object({
  configVersion: z.string().min(1),
  mode: z.enum(['offline-fixture', 'sim-http']).default('offline-fixture'),
  environment: EnvironmentSchema,
  fixturesDir: z.string().default('./fixtures'),
  simBaseUrl: z.string().url(),
  oauth: OAuthConfigSchema,
  proposalPolicy: ProposalPolicySchema,
  accountPolicies: z.record(z.string(), AccountPolicySchema),
  fxRatesToGbp: z.record(z.string().length(3), PositiveDecimalStringSchema),
});
export type SaxoMcpConfig = z.infer<typeof SaxoMcpConfigSchema>;

export function loadConfigFromFile(
  configPath: string,
  networkPolicy: NetworkPolicy = new NetworkPolicy(),
): SaxoMcpConfig {
  const absPath = resolve(configPath);
  let raw: unknown;
  try {
    raw = JSON.parse(readFileSync(absPath, 'utf-8'));
  } catch (err) {
    throw new ConfigurationError(
      'CONFIG_READ_ERROR',
      `Failed to read or parse config file at ${absPath}: ${err instanceof Error ? err.message : String(err)}`,
    );
  }

  const parsed = SaxoMcpConfigSchema.safeParse(raw);
  if (!parsed.success) {
    throw new ConfigurationError(
      'CONFIG_VALIDATION_ERROR',
      `Invalid configuration in ${absPath}: ${parsed.error.issues.map((i) => `${i.path.join('.')}: ${i.message}`).join('; ')}`,
    );
  }

  const config = parsed.data;
  // Validate SIM-only endpoints immediately at startup
  networkPolicy.assertSimApiUrl(config.simBaseUrl);
  networkPolicy.assertSimOAuthUrl(config.oauth.authorizationEndpoint);
  networkPolicy.assertSimOAuthUrl(config.oauth.tokenEndpoint);

  // Resolve relative fixturesDir relative to project root (parent of configs/) or config file
  const configDir = dirname(absPath);
  const resolvedFixturesDir = config.fixturesDir.startsWith('/')
    ? config.fixturesDir
    : resolve(configDir, '..', config.fixturesDir);

  return {
    ...config,
    fixturesDir: resolvedFixturesDir,
  };
}
