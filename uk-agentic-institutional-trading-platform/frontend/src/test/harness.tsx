import { render } from '@testing-library/react';
import type { RenderResult } from '@testing-library/react';
import type { ReactElement } from 'react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import type { Identity, Session } from '../api/types';
import { SessionProvider } from '../auth/SessionContext';
import { AnnouncerProvider } from '../lib/Announcer';
import { SystemProvider } from '../lib/SystemContext';
import health from './fixtures/health.json';
import identities from './fixtures/identities.json';
import type { Route as MockRoute } from './mockFetch';

/** A session for one of the real demo identities (from the captured /v1/dev/identities payload). The token is a placeholder. */
export function sessionFor(userId: string): Session {
  const identity = (identities.identities as Identity[]).find((i) => i.user_id === userId);
  if (!identity) throw new Error(`unknown demo identity ${userId}`);
  return { ...identity, token: `test-token-${userId}`, dev_only: true };
}

/** Routes every screen needs: the shell's health poll and the identity list. */
export const baseRoutes: MockRoute[] = [
  { path: '/v1/health', respond: { body: health } },
  { path: '/v1/dev/identities', respond: { body: identities } },
];

export interface RenderOptions {
  user?: string | null;
  /** initial URL */
  at?: string;
  /** route pattern the element is mounted on */
  path?: string;
}

export function renderScreen(element: ReactElement, options: RenderOptions = {}): RenderResult {
  const session = options.user === null ? null : sessionFor(options.user ?? 'demo.trader');
  return render(
    <MemoryRouter initialEntries={[options.at ?? '/']} future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
      <SessionProvider initialSession={session}>
        <AnnouncerProvider>
          <SystemProvider pollMs={0}>
            <Routes>
              <Route path={options.path ?? '*'} element={element} />
              <Route path="*" element={<p>other route</p>} />
            </Routes>
          </SystemProvider>
        </AnnouncerProvider>
      </SessionProvider>
    </MemoryRouter>,
  );
}
