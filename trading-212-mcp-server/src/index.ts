import { StdioServerTransport } from '@modelcontextprotocol/sdk/server/stdio.js';
import { createTrading212McpServer } from './mcp/server.js';
import { createRuntime } from './runtime.js';

async function main(): Promise<void> {
  const proposalStorePath = process.env.T212_PROPOSAL_STORE_PATH ?? './artifacts/proposals.json';
  const runtime = createRuntime({
    proposalStorePath,
  });

  const server = createTrading212McpServer(runtime);
  const transport = new StdioServerTransport();

  await server.connect(transport);
  console.error(
    `[trading-212-mcp-server] Ready on stdio (mode=${runtime.config.mode}, configVersion=${runtime.config.configVersion}, demoOnly=true)`,
  );
}

main().catch((error) => {
  console.error(
    '[trading-212-mcp-server] Fatal startup error:',
    error instanceof Error ? error.message : String(error),
  );
  process.exit(1);
});
