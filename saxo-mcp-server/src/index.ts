import { StdioServerTransport } from '@modelcontextprotocol/sdk/server/stdio.js';
import { createSaxoMcpRuntime, DEFAULT_CONFIG_PATH } from './runtime.js';

function resolveConfigPathFromArgs(argv: string[]): string {
  const flagIndex = argv.indexOf('--config');
  if (flagIndex !== -1 && argv[flagIndex + 1]) {
    return argv[flagIndex + 1]!;
  }
  return process.env.SAXO_MCP_CONFIG ?? DEFAULT_CONFIG_PATH;
}

async function main(): Promise<void> {
  const configPath = resolveConfigPathFromArgs(process.argv.slice(2));
  const approvalSecret = process.env.SAXO_APPROVAL_HMAC_SECRET;

  const runtime = createSaxoMcpRuntime({
    configPath,
    approvalSigningSecret: approvalSecret,
    auditSinks: [
      {
        write(record) {
          // Never write to stdout in stdio MCP servers — stdout is reserved for JSON-RPC frames
          process.stderr.write(`${JSON.stringify(record)}\n`);
        },
      },
    ],
  });

  const transport = new StdioServerTransport();
  await runtime.server.connect(transport);
  process.stderr.write(
    `[saxo-mcp-server] Ready on stdio (mode=${runtime.config.mode}, environment=${runtime.config.environment}, configVersion=${runtime.config.configVersion})\n`,
  );
}

main().catch((err) => {
  process.stderr.write(
    `[saxo-mcp-server] Fatal startup error: ${err instanceof Error ? err.message : String(err)}\n`,
  );
  process.exit(1);
});
