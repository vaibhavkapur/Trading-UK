import '@testing-library/jest-dom/vitest';
import { cleanup } from '@testing-library/react';
import { afterEach, vi } from 'vitest';

afterEach(() => {
  // node-environment suites (the contract test) have no DOM to clean
  if (typeof window !== 'undefined') {
    cleanup();
    window.sessionStorage.clear();
  }
  vi.unstubAllGlobals();
  vi.useRealTimers();
});
