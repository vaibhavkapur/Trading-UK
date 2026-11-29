import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { StdioServerTransport } from '@modelcontextprotocol/sdk/server/stdio.js';
import { loadConfigFile } from './config/loader.js';
import { createIgMcpServer } from './mcp/server.js';
import { createIgMcpRuntime } from './runtime.js';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const projectRoot = path.resolve(__dirname, '..');

async function main(): Promise<void> {
  const configArg = process.env.IG_MCP_CONFIG ?? path.resolve(projectRoot, 'configs/default.offline.json');
  const config = loadConfigFile(configArg);
  const runtime = createIgMcpRuntime({
    config,
    baseDir: projectRoot,
    approvalSigningKeyHex: process.env.IG_APPROVAL_SIGNING_KEY_HEX,
  });

  const server = createIgMcpServer(runtime);
  const transport = new StdioServerTransport();
  await server.connect(transport);
  process.stderr.write(
    `[ig-mcp-server] Connected via stdio | mode=${config.mode} | configVersion=${config.configVersion}\n`,
  );
}

main().catch((err) => {
  process.stderr.write(`[ig-mcp-server] Fatal startup error: ${err instanceof Error ? err.message : String(err)}\n`);
  process.exit(1);
});
