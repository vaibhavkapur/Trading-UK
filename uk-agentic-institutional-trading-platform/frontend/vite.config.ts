/// <reference types="vitest/config" />
import react from '@vitejs/plugin-react';
import { defineConfig, loadEnv } from 'vite';

// The terminal talks only to the local offline-simulation API. `/v1` is proxied so
// the browser never needs CORS and never talks to anything but this origin.
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), 'VITE_');
  const target = process.env.VITE_API_TARGET ?? env.VITE_API_TARGET ?? 'http://127.0.0.1:8031';
  const proxy = { '/v1': { target, changeOrigin: false } };
  return {
    plugins: [react()],
    server: { host: '127.0.0.1', port: 5173, strictPort: true, proxy },
    preview: { host: '127.0.0.1', port: 5173, strictPort: true, proxy },
    build: { outDir: 'dist', sourcemap: false, target: 'es2022' },
    test: {
      globals: true,
      environment: 'jsdom',
      setupFiles: ['./src/test/setup.ts'],
      include: ['src/**/*.test.{ts,tsx}'],
      environmentMatchGlobs: [['src/contracts/**', 'node']],
      css: false,
      testTimeout: 15000,
    },
  };
});
