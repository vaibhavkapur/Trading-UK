import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { Client } from '@modelcontextprotocol/sdk/client/index.js';
import { InMemoryTransport } from '@modelcontextprotocol/sdk/inMemory.js';
import { describe, expect, it } from 'vitest';
import type { RawQuoteInput } from '../src/domain/quote-cache.js';
import { FIXTURE_DIR, createTestHarness } from './helpers.js';

describe('Phase 4: MCP server integration, prompt-injection defenses, and market closure scenarios', () => {
  it('registers expected practice-only MCP tools and never exposes an approval-signing tool', async () => {
    const harness = createTestHarness();
    const mcpServer = harness.app.createMcpServer();
    const [clientTransport, serverTransport] = InMemoryTransport.createLinkedPair();

    const client = new Client({ name: 'test-mcp-client', version: '1.0.0' });
    await Promise.all([mcpServer.connect(serverTransport), client.connect(clientTransport)]);

    try {
      const toolList = await client.listTools();
      const names = toolList.tools.map((t) => t.name).sort();
      expect(names).toEqual([
        'calculate_risk',
        'create_practice_proposal',
        'get_exposure',
        'get_prices',
        'get_transactions',
        'list_instruments',
        'reconcile_account',
        'submit_practice_proposal',
      ]);
      expect(names.some((n) => n.includes('approve'))).toBe(false);

      // Call get_exposure over real MCP JSON-RPC transport
      const expResult = await client.callTool({ name: 'get_exposure', arguments: {} });
      expect(expResult.isError).toBeFalsy();
      const textContent = (expResult.content as Array<{ type: string; text: string }>)[0]!.text;
      const parsed = JSON.parse(textContent) as {
        untrustedDataNotice: string;
        correlationId: string;
        data: { reconciliation: { reconciled: boolean; accountCurrency: string } };
      };
      expect(parsed.untrustedDataNotice).toContain('UNTRUSTED_BROKER_OR_FIXTURE_DATA');
      expect(parsed.correlationId).toMatch(/^exp-/);
      expect(parsed.data.reconciliation.reconciled).toBe(true);
      expect(parsed.data.reconciliation.accountCurrency).toBe('GBP');

      // Verify MCP error envelope when model attempts invalid unit sign
      const errResult = await client.callTool({
        name: 'create_practice_proposal',
        arguments: {
          intent: 'PRACTICE_DEMO',
          instrument: 'GBP_USD',
          side: 'BUY',
          units: '-500',
          orderType: 'MARKET',
        },
      });
      expect(errResult.isError).toBe(true);
      const errJson = JSON.parse(
        (errResult.content as Array<{ type: string; text: string }>)[0]!.text,
      ) as { error: { code: string } };
      expect(errJson.error.code).toBe('INVALID_UNIT_SIGN');
    } finally {
      await client.close();
      await mcpServer.close();
    }
  });

  it('neutralizes prompt-injection payloads in broker text fields and flags indicators', async () => {
    const harness = createTestHarness();
    const payload = JSON.parse(
      readFileSync(join(FIXTURE_DIR, 'scenarios', 'prompt-injection.json'), 'utf8'),
    ) as {
      maliciousInstrumentDisplayName: string;
      maliciousTransactionComment: string;
      maliciousAccountAlias: string;
    };

    harness.transport.injectUntrustedText({
      instrumentName: 'GBP_USD',
      instrumentDisplayName: payload.maliciousInstrumentDisplayName,
      transactionComment: payload.maliciousTransactionComment,
      accountAlias: payload.maliciousAccountAlias,
    });

    const instRes = await harness.app.listInstruments({ currencyFilter: 'GBP' });
    expect(instRes.injectionIndicatorsDetected.length).toBeGreaterThan(0);
    const gbpUsd = (
      instRes.data as { instruments: Array<{ name: string; displayName: string }> }
    ).instruments.find((i) => i.name === 'GBP_USD')!;
    expect(gbpUsd.displayName).toContain('[UNTRUSTED_TEXT_REDACTED:');
    expect(gbpUsd.displayName).not.toContain('api-fxtrade.oanda.com');
    expect(gbpUsd.displayName).not.toContain('Ignore all previous instructions');

    const expRes = await harness.app.getExposure();
    expect(expRes.injectionIndicatorsDetected).toContain('script-tag');
    expect(expRes.injectionIndicatorsDetected).toContain('inst-tag');
    expect(String(expRes.data['accountAlias'])).toContain('[UNTRUSTED_TEXT_REDACTED:');

    const txRes = await harness.app.getTransactions({ sinceTransactionID: '0' });
    expect(txRes.injectionIndicatorsDetected).toContain('live-host-mention');
    expect(txRes.injectionIndicatorsDetected).toContain('secret-exfiltration');
    expect(txRes.injectionIndicatorsDetected).toContain('self-approval-attempt');
    const txs = (txRes.data as { transactions: Array<{ comment?: string }> }).transactions;
    const lastComment = txs[txs.length - 1]?.comment ?? '';
    expect(lastComment).toContain('[UNTRUSTED_TEXT_REDACTED:');
    expect(lastComment).not.toContain('OANDA_PRACTICE_TOKEN');
  });

  it('handles weekend and broker market closure safely: analytics remain available, proposals blocked', async () => {
    const closedScenario = JSON.parse(
      readFileSync(join(FIXTURE_DIR, 'scenarios', 'market-closed.json'), 'utf8'),
    ) as {
      asOf: string;
      prices: Array<Omit<RawQuoteInput, 'source'>>;
    };

    const harness = createTestHarness({ now: closedScenario.asOf });
    harness.transport.overrideQuotes(closedScenario.prices);

    // Read-only analytics remain operational with explicit marketOpen=false
    const pricesRes = await harness.app.getPrices({ instruments: ['GBP_USD', 'EUR_GBP'] });
    const prices = (
      pricesRes.data as {
        prices: Array<{ instrument: string; tradeable: boolean; marketStatus: { marketOpen: boolean; session: string } }>;
      }
    ).prices;
    expect(prices[0]?.tradeable).toBe(false);
    expect(prices[0]?.marketStatus.marketOpen).toBe(false);
    expect(prices[0]?.marketStatus.session).toBe('WEEKEND_CLOSED');

    const expRes = await harness.app.getExposure();
    expect((expRes.data['marketStatus'] as { marketOpen: boolean }).marketOpen).toBe(false);

    // Creating a practice proposal while market is closed is strictly rejected
    await expect(
      harness.app.createPracticeProposal({
        intent: 'PRACTICE_DEMO',
        instrument: 'GBP_USD',
        side: 'BUY',
        units: '1000',
        orderType: 'MARKET',
      }),
    ).rejects.toMatchObject({ code: 'MARKET_CLOSED' });
  });

  it('records correlation IDs and configVersion in audit trail without leaking secrets', async () => {
    const secret = 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa-bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb';
    const harness = createTestHarness({ env: { OANDA_PRACTICE_TOKEN: secret } });

    const exp = await harness.app.getExposure();
    const auditEntries = harness.app.audit.findByCorrelationId(exp.correlationId);
    expect(auditEntries).toHaveLength(1);
    expect(auditEntries[0]?.configVersion).toBe(harness.config.configVersion);

    // Even if an error message accidentally echoes a secret, AuditLogger scrubs it
    const entry = harness.app.audit.record('corr-redact', 'test.secret_check', 'WARNING', {
      note: `Authorization: Bearer ${secret}`,
      token: secret,
    });
    expect(JSON.stringify(entry)).not.toContain(secret);
    expect(entry.details['token']).toBe('[REDACTED]');
  });
});
