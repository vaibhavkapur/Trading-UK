import { vi } from 'vitest';

/**
 * Mocked fetch layer for component tests. Routes answer with payloads captured from the
 * running backend (src/test/fixtures/*.json); every request is recorded for assertions.
 */
export interface RecordedCall {
  method: string;
  path: string;
  search: URLSearchParams;
  body: unknown;
  headers: Record<string, string>;
}

export interface MockResponse {
  status?: number;
  body?: unknown;
  /** raw text body (to imitate a non-JSON 500) */
  text?: string;
  /** never resolve (to hold a loading state on screen) */
  pending?: boolean;
}

export type Responder = MockResponse | ((call: RecordedCall) => MockResponse);

export interface Route {
  method?: 'GET' | 'POST';
  /** path without the query string, e.g. `/v1/orders`, or a pattern */
  path: string | RegExp;
  respond: Responder;
}

export interface FetchMock {
  calls: RecordedCall[];
  callsTo: (method: string, path: string | RegExp) => RecordedCall[];
  /** replace or add a route at runtime (latest definition wins) */
  on: (route: Route) => void;
}

function matches(route: Route, call: RecordedCall): boolean {
  if ((route.method ?? 'GET') !== call.method) return false;
  return typeof route.path === 'string' ? route.path === call.path : route.path.test(call.path);
}

export function installFetchMock(initial: Route[]): FetchMock {
  const routes = [...initial].reverse();
  const calls: RecordedCall[] = [];

  const impl = async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
    const url = new URL(String(input), 'http://terminal.test');
    const headers: Record<string, string> = {};
    for (const [key, value] of Object.entries((init?.headers ?? {}) as Record<string, string>)) headers[key.toLowerCase()] = value;
    const call: RecordedCall = {
      method: (init?.method ?? 'GET').toUpperCase(),
      path: url.pathname,
      search: url.searchParams,
      body: typeof init?.body === 'string' ? JSON.parse(init.body) : undefined,
      headers,
    };
    calls.push(call);
    const route = routes.find((r) => matches(r, call));
    if (!route) {
      return new Response(JSON.stringify({ error: { code: 'NOT_FOUND', message: `no mock route for ${call.method} ${call.path}`, details: {} } }), { status: 404 });
    }
    const answer = typeof route.respond === 'function' ? route.respond(call) : route.respond;
    if (answer.pending) return new Promise<Response>(() => undefined);
    const status = answer.status ?? 200;
    const text = answer.text ?? JSON.stringify(answer.body ?? null);
    return new Response(text, { status, headers: { 'Content-Type': answer.text === undefined ? 'application/json' : 'text/plain' } });
  };

  vi.stubGlobal('fetch', vi.fn(impl));
  return {
    calls,
    callsTo: (method, path) => calls.filter((c) => c.method === method && (typeof path === 'string' ? c.path === path : path.test(c.path))),
    on: (route) => { routes.unshift(route); },
  };
}
