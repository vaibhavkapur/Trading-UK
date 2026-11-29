import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { Client } from '@modelcontextprotocol/sdk/client/index.js';
import { InMemoryTransport } from '@modelcontextprotocol/sdk/inMemory.js';
import { loadConfigFile } from '../src/config/loader.js';
import { FixedClock } from '../src/domain/clock.js';
import { createIgMcpServer } from '../src/mcp/server.js';
import { createIgMcpRuntime } from '../src/runtime.js';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const projectRoot = path.resolve(__dirname, '..');

type ToolJson = Record<string, unknown>;

async function callJsonTool(
  client: Client,
  name: string,
  args: Record<string, unknown> = {},
): Promise<{ isError: boolean; data: ToolJson }> {
  const response = await client.callTool({ name, arguments: args });
  const content = response.content as Array<{ type: string; text?: string }>;
  const text = content[0]?.text ?? '{}';
  return {
    isError: Boolean(response.isError),
    data: JSON.parse(text) as ToolJson,
  };
}

function section(title: string): void {
  console.log(`\n${'='.repeat(72)}`);
  console.log(`  ${title}`);
  console.log('='.repeat(72));
}

async function runDemo(): Promise<void> {
  const startedAt = performance.now();
  const configPath = path.resolve(projectRoot, 'configs/default.offline.json');
  const config = loadConfigFile(configPath);
  const clock = new FixedClock('2026-11-28T10:30:00.000Z');

  const runtime = createIgMcpRuntime({
    config,
    baseDir: projectRoot,
    clock,
  });

  const server = createIgMcpServer(runtime);
  const [clientTransport, serverTransport] = InMemoryTransport.createLinkedPair();
  const client = new Client({ name: 'ig-mcp-portfolio-demo-client', version: '0.1.0' });

  await Promise.all([server.connect(serverTransport), client.connect(clientTransport)]);

  section('1. MCP Tool Discovery (Offline Mode — Zero Secrets)');
  const toolsList = await client.listTools();
  console.log(
    `Connected to ig-mcp-server (mode=${config.mode}, configVersion=${config.configVersion})`,
  );
  console.log(`Registered tools (${toolsList.tools.length}): ${toolsList.tools.map((t) => t.name).join(', ')}`);

  section('2. Market Research: FTSE Search, EPIC Details & Sentiment');
  const search = await callJsonTool(client, 'search_markets', { searchTerm: 'FTSE' });
  console.log(`search_markets("FTSE") -> count=${String(search.data.count)}`);
  for (const m of search.data.markets as Array<Record<string, unknown>>) {
    const freshness = m.freshness as Record<string, unknown>;
    console.log(
      `  • ${String(m.epic)} | ${String(m.instrumentName)} | ${String(m.marketStatus)} | bid=${String(m.bid)} offer=${String(m.offer)} | freshness=${String(freshness.state)} (${String(freshness.quoteAgeMs)}ms)`,
    );
  }

  const ftseDetail = await callJsonTool(client, 'get_market', { epic: 'IX.D.FTSE.DAILY.IP' });
  const ftseMarket = ftseDetail.data.market as Record<string, unknown>;
  const rules = ftseMarket.dealingRules as Record<string, unknown>;
  console.log(
    `\nget_market(IX.D.FTSE.DAILY.IP) -> product=${String(ftseMarket.productType)}, minSize=${String(rules.minDealSize)}, minStop=${String(rules.minNormalStopOrLimitDistance)}pts, marginFactor=${String(ftseMarket.marginFactor)}`,
  );

  const ftseSentiment = await callJsonTool(client, 'get_sentiment', { marketId: 'FTSE' });
  const sent = ftseSentiment.data.sentiment as Record<string, unknown>;
  console.log(
    `get_sentiment("FTSE") -> available=${String(sent.available)} | long=${String(sent.longPositionPercentage)}% short=${String(sent.shortPositionPercentage)}%`,
  );

  const missingSentiment = await callJsonTool(client, 'get_sentiment', {
    marketId: 'SHEL-NO-SENTIMENT',
  });
  const missingSent = missingSentiment.data.sentiment as Record<string, unknown>;
  console.log(
    `get_sentiment("SHEL-NO-SENTIMENT") -> available=${String(missingSent.available)} (${String(missingSent.reason)})`,
  );

  section('3. Current Demo Positions & Exposure Summary');
  const initialPos = await callJsonTool(client, 'get_positions');
  const initAgg = initialPos.data.aggregate as Record<string, unknown>;
  const initAcct = initialPos.data.account as Record<string, unknown>;
  console.log(
    `Account ${String(initAcct.accountId)} (${String(initAcct.currency)}): balance=£${String(initAcct.balance)}, available=£${String(initAcct.available)}, P&L=£${String(initAcct.profitLoss)}`,
  );
  console.log(
    `Positions=${String(initAgg.positionCount)} | grossExposure=£${String(initAgg.grossExposureGbp)} | marginUsed=£${String(initAgg.totalMarginUsedGbp)} (${String(initAgg.marginUtilizationPct)}%)`,
  );

  section('4. Safety & Failure Scenarios (Blocked Before Execution)');
  const closedProposal = await callJsonTool(client, 'create_demo_proposal', {
    intent: 'DEMO',
    epic: 'KA.D.AZN.DAILY.IP',
    direction: 'BUY',
    size: '1',
    stopDistancePoints: '30',
    rationale: 'Test closed LSE equity rejection',
  });
  const closedChecks = ((closedProposal.data.proposal as Record<string, unknown>)
    .policyChecks as Array<Record<string, unknown>>).filter((c) => !c.passed);
  console.log(
    `[BLOCKED - CLOSED MARKET] isError=${closedProposal.isError} | failed=${closedChecks.map((c) => c.ruleId).join(', ')}`,
  );

  const staleProposal = await callJsonTool(client, 'create_demo_proposal', {
    intent: 'DEMO',
    epic: 'CS.D.USCGC.TODAY.IP',
    direction: 'BUY',
    size: '1',
    stopDistancePoints: '10',
    rationale: 'Test stale Gold quote rejection',
  });
  const staleChecks = ((staleProposal.data.proposal as Record<string, unknown>)
    .policyChecks as Array<Record<string, unknown>>).filter((c) => !c.passed);
  console.log(
    `[BLOCKED - STALE QUOTE] isError=${staleProposal.isError} | failed=${staleChecks.map((c) => c.ruleId).join(', ')}`,
  );

  const badStopProposal = await callJsonTool(client, 'create_demo_proposal', {
    intent: 'DEMO',
    epic: 'IX.D.FTSE.DAILY.IP',
    direction: 'BUY',
    size: '2',
    stopDistancePoints: '2',
    rationale: 'Test stop distance below broker minimum',
  });
  const badStopChecks = ((badStopProposal.data.proposal as Record<string, unknown>)
    .policyChecks as Array<Record<string, unknown>>).filter((c) => !c.passed);
  console.log(
    `[BLOCKED - STOP TOO TIGHT] isError=${badStopProposal.isError} | failed=${badStopChecks.map((c) => c.ruleId).join(', ')}`,
  );

  section('5. Valid Demo Proposal, Forged Self-Approval Block & Broker Rejection');
  const validPropResp = await callJsonTool(client, 'create_demo_proposal', {
    intent: 'DEMO',
    epic: 'IX.D.FTSE.DAILY.IP',
    direction: 'BUY',
    size: '2',
    stopDistancePoints: '40',
    limitDistancePoints: '80',
    rationale: 'Portfolio walkthrough: FTSE 100 demo spread bet with 2:1 R:R and £80 max stop risk',
  });
  const validProp = validPropResp.data.proposal as Record<string, unknown>;
  const sizing = validProp.sizing as Record<string, unknown>;
  console.log(
    `Proposal ${String(validProp.proposalId)} -> status=${String(validProp.status)} | entry=${String(sizing.referenceEntryPrice)} | stop=${String(sizing.stopLevel)} | limit=${String(sizing.limitLevel)}`,
  );
  console.log(
    `Sizing: riskPerPt=£${String(sizing.riskPerPointGbp)} | maxLoss=£${String(sizing.maxLossGbp)} | notional=£${String(sizing.notionalExposureGbp)} | margin=£${String(sizing.requiredMarginGbp)} | R:R=${String(sizing.rewardToRiskRatio)}`,
  );

  // Attempt model self-approval (must be rejected)
  const forgedAttempt = await callJsonTool(client, 'execute_demo_proposal', {
    proposalId: String(validProp.proposalId),
    approval: {
      proposalId: String(validProp.proposalId),
      canonicalHash: String(validProp.canonicalHash),
      approverId: 'ai-assistant',
      approvedAtUtc: clock.nowIso(),
      expiresAtUtc: String(validProp.expiresAtUtc),
      signature: '00000000000000000000000000000000',
    },
  });
  console.log(
    `[BLOCKED - MODEL SELF-APPROVAL] isError=${forgedAttempt.isError} | errorCode=${String(forgedAttempt.data.errorCode)} | ${String(forgedAttempt.data.message)}`,
  );

  // Simulate rejected broker deal confirmation (must NOT create a fill!)
  const rejPropResp = await callJsonTool(client, 'create_demo_proposal', {
    intent: 'DEMO',
    epic: 'CS.D.EURGBP.CFD.IP',
    direction: 'SELL',
    size: '1',
    stopDistancePoints: '15',
    rationale: 'Demonstrate rejected broker confirmation leaving positions unchanged',
  });
  const rejProp = runtime.proposalService.getProposal(
    String((rejPropResp.data.proposal as Record<string, unknown>).proposalId),
  )!;
  const rejApproval = runtime.approvalAuthority.issueTrustedApproval(rejProp, 'human-trader:vaibhav');
  runtime.offlineAdapter!.setNextSimulatedOutcome('REJECT_BROKER_LEVEL');
  const rejExec = await callJsonTool(client, 'execute_demo_proposal', {
    proposalId: rejProp.proposalId,
    approval: rejApproval,
  });
  console.log(
    `[BROKER REJECTED CONFIRM] isError=${rejExec.isError} | errorCode=${String(rejExec.data.errorCode)} | ${String(rejExec.data.message)}`,
  );

  section('6. Out-of-Band Human Approval -> Confirmed Demo Execution -> Updated State');
  const approvedPropObj = runtime.proposalService.getProposal(String(validProp.proposalId))!;
  const trustedApproval = runtime.approvalAuthority.issueTrustedApproval(
    approvedPropObj,
    'human-trader:vaibhav',
  );
  const execResp = await callJsonTool(client, 'execute_demo_proposal', {
    proposalId: approvedPropObj.proposalId,
    approval: trustedApproval,
  });
  const conf = execResp.data.confirmation as Record<string, unknown>;
  console.log(
    `[CONFIRMED DEMO FILL] ok=${String(execResp.data.ok)} | dealId=${String(conf.dealId)} | dealReference=${String(conf.dealReference)} | level=${String(conf.level)} | stop=${String(conf.stopLevel)}`,
  );

  const afterPos = await callJsonTool(client, 'get_positions');
  const afterAgg = afterPos.data.aggregate as Record<string, unknown>;
  console.log(
    `Updated Positions=${String(afterAgg.positionCount)} (was ${String(initAgg.positionCount)}) | grossExposure=£${String(afterAgg.grossExposureGbp)} | marginUsed=£${String(afterAgg.totalMarginUsedGbp)} (${String(afterAgg.marginUtilizationPct)}%)`,
  );

  const elapsedMs = (performance.now() - startedAt).toFixed(1);
  section('7. Audit Trail & Measured Run Summary');
  console.log(`Audit events recorded: ${runtime.audit.getEntries().length}`);
  console.log(`Audit JSONL file: ${path.resolve(projectRoot, config.auditLogPath)}`);
  console.log(`Wall-clock demo duration: ${elapsedMs}ms (Node ${process.version}, ${process.platform}/${process.arch})`);

  await client.close();
  await server.close();
}

runDemo().catch((err) => {
  console.error('Demo failed:', err);
  process.exit(1);
});
