// Starts the offline-simulation API for the browser e2e run on a FRESH temporary SQLite database.
// The database lives in a new directory under the OS temp dir and is removed when the server stops.
import { spawn } from 'node:child_process';
import { existsSync, mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const repoRoot = resolve(dirname(fileURLToPath(import.meta.url)), '..', '..');
const port = process.env.E2E_API_PORT ?? '8041';
const python = process.env.E2E_PYTHON ?? join(repoRoot, '.venv', 'bin', 'python');
if (!existsSync(python)) {
  console.error(`e2e: Python interpreter not found at ${python}. Set E2E_PYTHON or create the repo virtualenv.`);
  process.exit(1);
}

const dataDir = mkdtempSync(join(tmpdir(), 'ukt-e2e-'));
const databasePath = join(dataDir, 'e2e.sqlite3');
console.log(`e2e: backend on 127.0.0.1:${port}, fresh database ${databasePath}`);

const child = spawn(python, ['-m', 'uvicorn', 'uk_trading.api.main:app', '--host', '127.0.0.1', '--port', port, '--log-level', 'warning'], {
  cwd: repoRoot,
  env: { ...process.env, UKT_DATABASE_URL: `sqlite:///${databasePath}` },
  stdio: 'inherit',
});

let cleaned = false;
function cleanup() {
  if (cleaned) return;
  cleaned = true;
  try {
    rmSync(dataDir, { recursive: true, force: true });
  } catch {
    /* best effort */
  }
}
function stop(signal) {
  if (!child.killed) child.kill(signal);
}
process.on('SIGTERM', () => stop('SIGTERM'));
process.on('SIGINT', () => stop('SIGINT'));
process.on('exit', cleanup);
child.on('exit', (code) => {
  cleanup();
  process.exit(code ?? 0);
});
