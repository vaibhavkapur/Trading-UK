import { writeFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { buildToolManifest } from '../src/runtime.js';

const __filename = fileURLToPath(import.meta.url);
const __dirname = dirname(__filename);
const outPath = resolve(__dirname, '..', 'docs', 'tool-manifest.json');

async function main(): Promise<void> {
  const manifest = await buildToolManifest();
  writeFileSync(outPath, `${JSON.stringify(manifest, null, 2)}\n`, 'utf-8');
  console.log(`Generated ${outPath} with ${manifest.toolCount} MCP tools.`);
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
