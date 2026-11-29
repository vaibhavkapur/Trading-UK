import { McpServer } from '@modelcontextprotocol/sdk/server/mcp.js';
import type { CallToolResult } from '@modelcontextprotocol/sdk/types.js';
import { z } from 'zod';
import { SaxoMcpError } from '../domain/errors.js';
import {
  AssetTypeSchema,
  EnvironmentSchema,
  ExecutionIntentSchema,
  OrderBuySellSchema,
  OrderDurationTypeSchema,
  OrderTypeSchema,
  PositiveDecimalStringSchema,
} from '../domain/types.js';
import { redactSensitiveData } from '../security/redaction.js';
import type { SaxoMcpService } from '../services/saxoService.js';

export const SERVER_NAME = 'saxo-mcp-server';
export const SERVER_VERSION = '0.1.0';

function okResult(payload: unknown): CallToolResult {
  const safe = redactSensitiveData(payload);
  return {
    content: [
      {
        type: 'text',
        text: JSON.stringify(safe, null, 2),
      },
    ],
  };
}

function errorResult(err: unknown): CallToolResult {
  if (err instanceof SaxoMcpError) {
    return {
      isError: true,
      content: [
        {
          type: 'text',
          text: JSON.stringify(redactSensitiveData(err.toStructured()), null, 2),
        },
      ],
    };
  }

  return {
    isError: true,
    content: [
      {
        type: 'text',
        text: JSON.stringify(
          {
            error: 'UnexpectedError',
            code: 'UNEXPECTED_ERROR',
            message: err instanceof Error ? redactSensitiveData(err.message) : 'Unknown error',
            retryable: false,
          },
          null,
          2,
        ),
      },
    ],
  };
}

export function createSaxoMcpServer(service: SaxoMcpService): McpServer {
  const server = new McpServer(
    {
      name: SERVER_NAME,
      version: SERVER_VERSION,
    },
    {
      capabilities: {
        tools: {},
      },
    },
  );

  // 1. search_instruments
  server.registerTool(
    'search_instruments',
    {
      title: 'Search Saxo SIM Instruments',
      description:
        'Search multi-asset Saxo SIM instruments by keyword, AssetType, or ExchangeId. Returns canonical (uic, assetType) identities and tick/lot specs.',
      inputSchema: {
        query: z.string().max(120).optional().describe('Keyword, symbol, description, or UIC substring'),
        assetTypes: z
          .array(AssetTypeSchema)
          .optional()
          .describe('Optional filter by one or more Saxo AssetTypes (e.g. Stock, Etf, FxSpot, Bond)'),
        exchangeId: z.string().max(32).optional().describe('Optional exchange filter (e.g. LSE, SBFX)'),
        limit: z.number().int().min(1).max(100).optional().describe('Max number of instruments to return (default 25)'),
        accountKey: z.string().optional().describe('Optional SIM accountKey to enforce account operation policy'),
      },
      annotations: { readOnlyHint: true, openWorldHint: false },
    },
    async (args) => {
      try {
        const res = await service.searchInstruments(args);
        return okResult(res);
      } catch (err) {
        return errorResult(err);
      }
    },
  );

  // 2. get_account
  server.registerTool(
    'get_account',
    {
      title: 'Get Saxo SIM Account Info',
      description:
        'Retrieve balances, margin metrics, policy permissions, and explicit SIM reporting/quote support status for one or all SIM accounts.',
      inputSchema: {
        accountKey: z
          .string()
          .min(1)
          .optional()
          .describe('Specific SIM accountKey; omit to list and compare all configured SIM accounts'),
      },
      annotations: { readOnlyHint: true, openWorldHint: false },
    },
    async (args) => {
      try {
        const res = await service.getAccount(args);
        return okResult(res);
      } catch (err) {
        return errorResult(err);
      }
    },
  );

  // 3. get_positions
  server.registerTool(
    'get_positions',
    {
      title: 'Get Saxo SIM Positions',
      description:
        'Retrieve open SIM positions with exact decimal cost basis, GBP exposure summary by asset class, and mark-to-market valuation where SIM quotes are available (unpriced positions are explicitly marked UNAVAILABLE).',
      inputSchema: {
        accountKey: z.string().min(1).optional().describe('Optional SIM accountKey filter'),
        assetType: AssetTypeSchema.optional().describe('Optional AssetType filter'),
      },
      annotations: { readOnlyHint: true, openWorldHint: false },
    },
    async (args) => {
      try {
        const res = await service.getPositions(args);
        return okResult(res);
      } catch (err) {
        return errorResult(err);
      }
    },
  );

  // 4. get_quote
  server.registerTool(
    'get_quote',
    {
      title: 'Get Saxo SIM Quote',
      description:
        'Fetch SIM quote for an exact (uic, assetType) pair where permitted. Rejects wrong AssetType for a UIC and marks missing/unentitled feeds UNAVAILABLE rather than fabricating prices.',
      inputSchema: {
        uic: z.number().int().positive().describe('Saxo Universal Instrument Code (positive integer)'),
        assetType: AssetTypeSchema.describe('Exact Saxo AssetType matching the UIC'),
        accountKey: z
          .string()
          .min(1)
          .optional()
          .describe('Optional SIM accountKey to enforce account/asset quote permissions'),
      },
      annotations: { readOnlyHint: true, openWorldHint: false },
    },
    async (args) => {
      try {
        const res = await service.getQuote(args);
        return okResult(res);
      } catch (err) {
        return errorResult(err);
      }
    },
  );

  // 5. get_capabilities
  server.registerTool(
    'get_capabilities',
    {
      title: 'Get SIM Capabilities & Auth Status',
      description:
        'Inspect redacted SIM OAuth token status, blocked live-endpoint guarantees, missing SIM reporting capabilities, and per-account/asset policies.',
      inputSchema: {},
      annotations: { readOnlyHint: true, openWorldHint: false },
    },
    async () => {
      try {
        const res = service.getCapabilitiesAndAuth();
        return okResult(res);
      } catch (err) {
        return errorResult(err);
      }
    },
  );

  // 6. propose_order
  server.registerTool(
    'propose_order',
    {
      title: 'Create Expiring SIM Order Proposal',
      description:
        'Preview and store an expiring SIM-only demo order proposal with explicit account, UIC/AssetType, exact decimal quantity, stale-data checks, and capability/risk limits. Requires out-of-band human approval before submission.',
      inputSchema: {
        accountKey: z.string().min(1).describe('Target SIM accountKey'),
        uic: z.number().int().positive().describe('Saxo UIC (positive integer)'),
        assetType: AssetTypeSchema.describe('Exact Saxo AssetType matching the UIC'),
        buySell: OrderBuySellSchema.describe('Order side: Buy or Sell'),
        orderType: OrderTypeSchema.describe('Order type: Market or Limit'),
        amount: PositiveDecimalStringSchema.describe('Exact decimal order quantity aligned with instrument lotSize'),
        limitPrice: PositiveDecimalStringSchema.optional().describe(
          'Exact decimal limit price aligned with instrument tickSize (required for Limit orders, omitted for Market)',
        ),
        durationType: OrderDurationTypeSchema.default('DayOrder').describe('Order duration'),
        intent: ExecutionIntentSchema.describe('Must be literal "SIM_DEMO"; live execution is prohibited'),
        ttlSeconds: z
          .number()
          .int()
          .min(10)
          .max(900)
          .optional()
          .describe('Proposal expiry TTL in seconds (clamped by policy)'),
        externalReference: z
          .string()
          .max(64)
          .optional()
          .describe('Optional idempotent client reference for broker reconciliation'),
        rationale: z.string().max(240).optional().describe('Human-readable rationale for the demo proposal'),
      },
      annotations: { readOnlyHint: false, destructiveHint: false, openWorldHint: false },
    },
    async (args) => {
      try {
        const res = await service.proposeOrder(args);
        return okResult(res);
      } catch (err) {
        return errorResult(err);
      }
    },
  );

  // 7. get_proposal
  server.registerTool(
    'get_proposal',
    {
      title: 'Get SIM Order Proposal',
      description: 'Inspect the current state, payload hash, and expiration of a stored SIM order proposal.',
      inputSchema: {
        proposalId: z.string().min(1).describe('Proposal ID returned by propose_order'),
      },
      annotations: { readOnlyHint: true, openWorldHint: false },
    },
    async (args) => {
      try {
        const res = service.getProposal(args.proposalId);
        return okResult(res);
      } catch (err) {
        return errorResult(err);
      }
    },
  );

  // 8. list_proposals
  server.registerTool(
    'list_proposals',
    {
      title: 'List SIM Order Proposals',
      description: 'List stored SIM order proposals and their lifecycle states (refreshes expirations).',
      inputSchema: {
        accountKey: z.string().min(1).optional().describe('Optional SIM accountKey filter'),
      },
      annotations: { readOnlyHint: true, openWorldHint: false },
    },
    async (args) => {
      try {
        const res = service.listProposals(args.accountKey);
        return okResult(res);
      } catch (err) {
        return errorResult(err);
      }
    },
  );

  // 9. submit_approved_order
  // Note: NO approve_proposal tool is registered — human approvals can only be minted out-of-band via TrustedApprovalBridge.
  server.registerTool(
    'submit_approved_order',
    {
      title: 'Submit Human-Approved SIM Demo Order',
      description:
        'Submit an unexpired SIM demo order proposal ONLY with a cryptographically verified out-of-band human ApprovalReceipt. Re-checks capability policy, quote freshness, and reconciliation status.',
      inputSchema: {
        proposalId: z.string().min(1).describe('Proposal ID created by propose_order'),
        intent: ExecutionIntentSchema.describe('Must be literal "SIM_DEMO"'),
        approvalReceipt: z
          .object({
            proposalId: z.string().min(1),
            payloadHash: z.string().length(64),
            approverId: z.string().min(3),
            approvedAtUtc: z.string().datetime(),
            expiresAtUtc: z.string().datetime(),
            environment: EnvironmentSchema,
            reason: z.string().max(240).optional(),
            signature: z.string().min(32),
          })
          .optional()
          .describe('Out-of-band HMAC-signed human approval receipt from TrustedApprovalBridge'),
      },
      annotations: {
        readOnlyHint: false,
        destructiveHint: false,
        idempotentHint: true,
        openWorldHint: false,
      },
    },
    async (args) => {
      try {
        const res = await service.submitApprovedOrder(args);
        return okResult(res);
      } catch (err) {
        return errorResult(err);
      }
    },
  );

  // 10. reconcile_proposal
  server.registerTool(
    'reconcile_proposal',
    {
      title: 'Reconcile Ambiguous SIM Order Proposal',
      description:
        'Query Saxo SIM by externalReference before retrying any proposal that encountered an ambiguous broker timeout, preventing duplicate demo orders.',
      inputSchema: {
        proposalId: z.string().min(1).describe('Proposal ID to reconcile against SIM broker order ledger'),
      },
      annotations: {
        readOnlyHint: false,
        destructiveHint: false,
        idempotentHint: true,
        openWorldHint: false,
      },
    },
    async (args) => {
      try {
        const res = await service.reconcileProposal(args.proposalId);
        return okResult(res);
      } catch (err) {
        return errorResult(err);
      }
    },
  );

  return server;
}
