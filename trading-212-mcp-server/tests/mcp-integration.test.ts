import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { Client } from '@modelcontextprotocol/sdk/client/index.js';
import { InMemoryTransport } from '@modelcontextprotocol/sdk/inMemory.js';
import { describe, expect, it } from 'vitest';
import { FileProposalStore } from '../src/approval/authority.js';
import { OrderProposal } from '../src/domain/types.js';
import { createTrading212McpServer } from '../src/mcp/server.js';
import { createRuntime } from '../src/runtime.js';
import { FixtureTransport } from '../src/transport/fixtureTransport.js';

function parseMcpText(result: Awaited<ReturnType<Client['callTool']>>): Record<string, unknown> {
  const content = result.content as Array<{ type: string; text?: string }>;
  return JSON.parse(content[0]?.text ?? '{}') as Record<string, unknown>;
}

describe('MCP protocol end-to-end integration (Client <-> Server over InMemoryTransport)', () => {
  it('registers only documented read/demo tools and never exposes secret or approval-issuing tools', async () => {
    const runtime = createRuntime({ disableAuditFile: true });
    const server = createTrading212McpServer(runtime);
    const client = new Client({ name: 'test-inspector', version: '0.1.0' });
    const [cTransport, sTransport] = InMemoryTransport.createLinkedPair();

    await Promise.all([server.connect(sTransport), client.connect(cTransport)]);
    const { tools } = await client.listTools();
    const names = tools.map((t) => t.name).sort();

    expect(names).toEqual([
      'approve_demo_order',
      'get_account',
      'get_positions',
      'get_rate_limits',
      'list_instruments',
      'list_orders',
      'propose_order',
    ]);

    await client.close();
    await server.close();
  });

  it('supports read-only queries, cursor pagination, polling guidance, and full gated demo workflow', async () => {
    let nowMs = Date.parse('2026-11-28T10:01:00Z');
    const clock = () => new Date(nowMs);
    const runtime = createRuntime({ clock, disableAuditFile: true });
    const server = createTrading212McpServer(runtime);
    const client = new Client({ name: 'test-inspector', version: '0.1.0' });
    const [cTransport, sTransport] = InMemoryTransport.createLinkedPair();

    await Promise.all([server.connect(sTransport), client.connect(cTransport)]);

    // 1. list_instruments filter
    const instRes = parseMcpText(
      await client.callTool({
        name: 'list_instruments',
        arguments: { type: 'ETF', query: 'Vanguard' },
      }),
    );
    expect(instRes.ok).toBe(true);
    const instData = instRes.data as { items: Array<{ ticker: string }>; totalMatched: number };
    expect(instData.totalMatched).toBe(2);
    expect(instData.items.map((i) => i.ticker)).toContain('VUAGl_EQ');

    // 2. get_account & get_positions
    const acctRes = parseMcpText(await client.callTool({ name: 'get_account', arguments: {} }));
    expect(acctRes.ok).toBe(true);
    expect((acctRes.data as { executionEligible: boolean }).executionEligible).toBe(true);

    const posRes = parseMcpText(await client.callTool({ name: 'get_positions', arguments: {} }));
    expect(posRes.ok).toBe(true);
    const posData = posRes.data as {
      totalPositions: number;
      totalMarketValueGbp: string;
      items: Array<{ ticker: string; marketValueGbp: string }>;
    };
    expect(posData.totalPositions).toBe(3);
    // 80*84.50 (6760.00) + 400*8.125 (3250.00) + 32*106.20 (3398.40) = 13408.40
    expect(posData.totalMarketValueGbp).toBe('13408.40');

    // 3. list_orders cursor pagination + polling guidance
    const page1 = parseMcpText(
      await client.callTool({ name: 'list_orders', arguments: { scope: 'history', limit: 2 } }),
    );
    expect(page1.ok).toBe(true);
    expect((page1.pollingGuidance as { streamingSupported: boolean }).streamingSupported).toBe(
      false,
    );
    const p1Data = page1.data as {
      historicalOrders: Array<{ id: number }>;
      nextCursor: string | null;
      hasMore: boolean;
    };
    expect(p1Data.historicalOrders).toHaveLength(2);
    expect(p1Data.hasMore).toBe(true);
    expect(p1Data.nextCursor).toBe('2');

    const page2 = parseMcpText(
      await client.callTool({
        name: 'list_orders',
        arguments: { scope: 'history', limit: 2, cursor: p1Data.nextCursor! },
      }),
    );
    const p2Data = page2.data as { historicalOrders: Array<{ id: number }>; hasMore: boolean };
    expect(p2Data.historicalOrders).toHaveLength(2);
    expect(p2Data.historicalOrders[0]!.id).not.toBe(p1Data.historicalOrders[0]!.id);

    // 4. propose_order -> refuse without approval -> approve out-of-band -> execute
    nowMs += 60_000;
    const proposeRes = parseMcpText(
      await client.callTool({
        name: 'propose_order',
        arguments: {
          ticker: 'VUAGl_EQ',
          side: 'BUY',
          orderType: 'LIMIT',
          quantity: '5',
          limitPrice: '83.50',
        },
      }),
    );
    expect(proposeRes.ok).toBe(true);
    const proposal = (proposeRes.data as { proposal: OrderProposal }).proposal;

    const denied = await client.callTool({
      name: 'approve_demo_order',
      arguments: {
        proposalId: proposal.payload.proposalId,
        proposalDigest: proposal.proposalDigest,
      },
    });
    expect(denied.isError).toBe(true);
    expect((parseMcpText(denied).error as { code: string }).code).toBe(
      'APPROVAL_REQUIRED_OUT_OF_BAND',
    );

    const token = runtime.approvalAuthority.issueApproval({
      proposal: runtime.service.getProposal(proposal.payload.proposalId)!,
      approverId: 'operator.inspector',
      reason: 'Approved in MCP integration test',
    });

    const approved = await client.callTool({
      name: 'approve_demo_order',
      arguments: {
        proposalId: proposal.payload.proposalId,
        proposalDigest: proposal.proposalDigest,
        approvalToken: token,
      },
    });
    expect(approved.isError).toBe(false);
    const approvedJson = parseMcpText(approved);
    expect((approvedJson.data as { status: string }).status).toBe('EXECUTED');

    // 5. get_rate_limits
    const rl = parseMcpText(await client.callTool({ name: 'get_rate_limits', arguments: {} }));
    expect(rl.ok).toBe(true);
    expect((rl.data as { endpoints: unknown[] }).endpoints.length).toBeGreaterThanOrEqual(6);

    await client.close();
    await server.close();
  });

  it('surfaces rate limits and secret-redacted provider errors cleanly over MCP', async () => {
    const fakeSecret = 't212_demo_secret_xyz_98765';
    const runtime = createRuntime({
      disableAuditFile: true,
      secretOverrides: { T212_DEMO_API_KEY: fakeSecret },
    });
    const transport = runtime.transport as FixtureTransport;
    transport.faultInjection.injectRawErrorWithSecretOnEndpoint = {
      endpointKey: 'account_cash',
      status: 400,
      bodyText: `Upstream rejected Authorization: ${fakeSecret}`,
    };

    const server = createTrading212McpServer(runtime);
    const client = new Client({ name: 'test-errors', version: '0.1.0' });
    const [cTransport, sTransport] = InMemoryTransport.createLinkedPair();
    await Promise.all([server.connect(sTransport), client.connect(cTransport)]);

    const errRes = await client.callTool({ name: 'get_account', arguments: {} });
    expect(errRes.isError).toBe(true);
    const rawText = (errRes.content as Array<{ text: string }>)[0]!.text;
    expect(rawText).not.toContain(fakeSecret);
    expect(rawText).toContain('[REDACTED]');

    // Also test 429 rate-limit surfacing
    transport.faultInjection.injectRawErrorWithSecretOnEndpoint = undefined;
    transport.faultInjection.forceRateLimitEndpoint = 'positions';
    const rlRes = await client.callTool({ name: 'get_positions', arguments: {} });
    expect(rlRes.isError).toBe(true);
    const rlJson = parseMcpText(rlRes);
    expect((rlJson.error as { code: string; retryAfterSeconds: number }).code).toBe('RATE_LIMITED');
    expect((rlJson.error as { retryAfterSeconds: number }).retryAfterSeconds).toBeGreaterThan(0);

    await client.close();
    await server.close();
  });

  it('persists proposals across processes with FileProposalStore for operator CLI handoff', async () => {
    const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 't212-mcp-test-'));
    const storePath = path.join(tmpDir, 'proposals.json');
    try {
      const runtime = createRuntime({
        disableAuditFile: true,
        proposalStorePath: storePath,
      });
      const { proposal } = await runtime.service.proposeOrder(
        {
          ticker: 'VWRLl_EQ',
          side: 'BUY',
          orderType: 'LIMIT',
          quantity: '2',
          limitPrice: '105.00',
        },
        'corr_file_store',
      );

      const secondProcessStore = new FileProposalStore(storePath);
      const loaded = secondProcessStore.get(proposal.payload.proposalId);
      expect(loaded).toBeDefined();
      expect(loaded!.proposalDigest).toBe(proposal.proposalDigest);
    } finally {
      fs.rmSync(tmpDir, { recursive: true, force: true });
    }
  });
});
