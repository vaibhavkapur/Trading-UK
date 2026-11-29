import { z } from 'zod';

const instrumentNameSchema = z
  .string()
  .regex(/^[A-Z0-9]{3}_[A-Z0-9]{3}$/, 'Instrument must match OANDA format e.g. GBP_USD');

const decimalStringSchema = z
  .string()
  .regex(/^[+-]?\d+(?:\.\d+)?$/, 'Must be an exact decimal string without scientific notation');

export const listInstrumentsInputSchema = z
  .object({
    type: z.enum(['CURRENCY', 'METAL', 'CFD']).optional(),
    currencyFilter: z.string().regex(/^[A-Z]{3}$/).optional(),
  })
  .strict();

export const getPricesInputSchema = z
  .object({
    instruments: z.array(instrumentNameSchema).min(1).max(20),
    useCache: z.boolean().optional(),
  })
  .strict();

export const getExposureInputSchema = z
  .object({
    includePositionBreakdown: z.boolean().optional(),
  })
  .strict();

export const getTransactionsInputSchema = z
  .object({
    sinceTransactionID: z
      .string()
      .regex(/^\d+$/, 'sinceTransactionID must be a non-negative integer string')
      .optional(),
    limit: z.number().int().min(1).max(200).optional(),
  })
  .strict();

export const calculateRiskInputSchema = z
  .object({
    instrument: instrumentNameSchema,
    side: z.enum(['BUY', 'SELL']),
    units: decimalStringSchema,
    entryPrice: decimalStringSchema.optional(),
    stopLossPrice: decimalStringSchema.optional(),
  })
  .strict();

export const createPracticeProposalInputSchema = z
  .object({
    intent: z.literal('PRACTICE_DEMO'),
    instrument: instrumentNameSchema,
    side: z.enum(['BUY', 'SELL']),
    units: decimalStringSchema,
    orderType: z.enum(['MARKET', 'LIMIT']).default('MARKET'),
    limitPrice: decimalStringSchema.optional(),
    stopLossPrice: decimalStringSchema.optional(),
    takeProfitPrice: decimalStringSchema.optional(),
    rationale: z.string().max(240).optional(),
  })
  .strict();

export const humanApprovalProofSchema = z
  .object({
    proposalId: z.string().min(1),
    proposalHash: z.string().regex(/^[a-f0-9]{64}$/),
    approverId: z.string().min(1).max(80),
    approverType: z.enum(['HUMAN_OPERATOR', 'MODEL', 'AGENT', 'AUTO']),
    approvedAt: z.string().datetime(),
    expiresAt: z.string().datetime(),
    signature: z.string().regex(/^[a-f0-9]{64}$/),
  })
  .strict();

export const submitPracticeProposalInputSchema = z
  .object({
    proposalId: z.string().min(1),
    approvalProof: humanApprovalProofSchema.optional(),
  })
  .strict();

export const reconcileAccountInputSchema = z.object({}).strict();

export type ListInstrumentsInput = z.infer<typeof listInstrumentsInputSchema>;
export type GetPricesInput = z.infer<typeof getPricesInputSchema>;
export type GetExposureInput = z.infer<typeof getExposureInputSchema>;
export type GetTransactionsInput = z.infer<typeof getTransactionsInputSchema>;
export type CalculateRiskInput = z.infer<typeof calculateRiskInputSchema>;
export type CreatePracticeProposalInput = z.infer<typeof createPracticeProposalInputSchema>;
export type SubmitPracticeProposalInput = z.infer<typeof submitPracticeProposalInputSchema>;
