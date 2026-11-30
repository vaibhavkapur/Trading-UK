import { useCallback, useEffect, useRef, useState } from 'react';
import type { ApiError } from '../api/client';
import { apiRequest, toApiError } from '../api/client';
import { useSession } from '../auth/SessionContext';

export interface AsyncState<T> {
  data: T | null;
  error: ApiError | null;
  /** first load, nothing to show yet */
  loading: boolean;
  /** a reload or poll while older data is still on screen */
  refreshing: boolean;
  /** wall-clock time of the last successful response (browser clock, not the scenario clock) */
  fetchedAt: Date | null;
  reload: () => void;
}

export interface UseApiOptions {
  /** poll interval in ms; omitted = no polling */
  pollMs?: number;
  /** stop polling after this many polls (bounded polling); the caller can resume by toggling `paused` */
  maxPolls?: number;
  paused?: boolean;
  /** send the request without a bearer token (health, identities) */
  anonymous?: boolean;
}

/**
 * GET `path` with the current session token. `path = null` disables the request.
 * A failed poll keeps the previous data on screen and reports the error beside it.
 */
export function useApi<T>(path: string | null, options: UseApiOptions = {}): AsyncState<T> & { pollsLeft: number | null } {
  const { session } = useSession();
  const token = options.anonymous ? null : session?.token ?? null;
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [loading, setLoading] = useState<boolean>(path !== null);
  const [refreshing, setRefreshing] = useState(false);
  const [fetchedAt, setFetchedAt] = useState<Date | null>(null);
  const [nonce, setNonce] = useState(0);
  const [polls, setPolls] = useState(0);
  const key = `${path ?? ''}|${token ?? ''}`;
  const lastKey = useRef<string | null>(null);

  useEffect(() => {
    if (path === null) {
      setData(null);
      setError(null);
      setLoading(false);
      lastKey.current = null;
      return;
    }
    const controller = new AbortController();
    const fresh = lastKey.current !== key;
    lastKey.current = key;
    if (fresh) {
      setData(null);
      setError(null);
      setLoading(true);
    } else {
      setRefreshing(true);
    }
    apiRequest<T>(path, { token, signal: controller.signal })
      .then((body) => {
        setData(body);
        setError(null);
        setFetchedAt(new Date());
      })
      .catch((err: unknown) => {
        if (controller.signal.aborted) return;
        setError(toApiError(err));
      })
      .finally(() => {
        if (controller.signal.aborted) return;
        setLoading(false);
        setRefreshing(false);
      });
    return () => controller.abort();
    // eslint-disable-next-line react-hooks/exhaustive-deps -- `key` covers path and token
  }, [key, nonce]);

  const { pollMs, maxPolls, paused } = options;
  const exhausted = maxPolls !== undefined && polls >= maxPolls;
  useEffect(() => {
    if (!pollMs || paused || exhausted || path === null) return;
    const id = window.setInterval(() => {
      if (document.visibilityState === 'hidden') return;
      setPolls((n) => n + 1);
      setNonce((n) => n + 1);
    }, pollMs);
    return () => window.clearInterval(id);
  }, [pollMs, paused, exhausted, path]);

  useEffect(() => {
    // pausing and resuming grants a fresh polling budget
    if (paused) setPolls(0);
  }, [paused]);

  const reload = useCallback(() => setNonce((n) => n + 1), []);
  return { data, error, loading, refreshing, fetchedAt, reload, pollsLeft: maxPolls === undefined ? null : Math.max(maxPolls - polls, 0) };
}

export interface MutationState<TBody, TResult> {
  run: (body: TBody) => Promise<TResult | null>;
  pending: boolean;
  error: ApiError | null;
  result: TResult | null;
  reset: () => void;
}

/** POST helper with pending / error state; resolves to null on failure (the error is in state). */
export function useMutation<TBody, TResult>(path: string | ((body: TBody) => string), toPayload?: (body: TBody) => unknown): MutationState<TBody, TResult> {
  const { session } = useSession();
  const token = session?.token ?? null;
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<ApiError | null>(null);
  const [result, setResult] = useState<TResult | null>(null);
  const pathRef = useRef(path);
  pathRef.current = path;
  const payloadRef = useRef(toPayload);
  payloadRef.current = toPayload;

  const run = useCallback(async (body: TBody) => {
    setPending(true);
    setError(null);
    try {
      const target = typeof pathRef.current === 'function' ? pathRef.current(body) : pathRef.current;
      const payload = payloadRef.current ? payloadRef.current(body) : body;
      const response = await apiRequest<TResult>(target, { method: 'POST', body: payload, token });
      setResult(response);
      return response;
    } catch (err) {
      setError(toApiError(err));
      return null;
    } finally {
      setPending(false);
    }
  }, [token]);

  const reset = useCallback(() => {
    setError(null);
    setResult(null);
  }, []);

  return { run, pending, error, result, reset };
}
