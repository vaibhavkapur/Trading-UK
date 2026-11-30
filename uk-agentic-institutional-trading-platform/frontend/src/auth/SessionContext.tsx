import { createContext, useCallback, useContext, useEffect, useMemo, useState } from 'react';
import type { ReactNode } from 'react';
import type { ApiError } from '../api/client';
import { apiRequest, toApiError } from '../api/client';
import type { IdentitiesResponse, Identity, Session } from '../api/types';

const STORAGE_KEY = 'ukt.dev-session';

export interface SessionState {
  session: Session | null;
  identities: Identity[];
  identitiesError: ApiError | null;
  signingIn: boolean;
  signInError: ApiError | null;
  signIn: (userId: string) => Promise<boolean>;
  signOut: () => void;
  can: (permission: string) => boolean;
  reloadIdentities: () => void;
}

const SessionContext = createContext<SessionState | null>(null);

function loadStored(): Session | null {
  try {
    const raw = window.sessionStorage.getItem(STORAGE_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as Session;
    return typeof parsed?.token === 'string' && Array.isArray(parsed.permissions) ? parsed : null;
  } catch {
    return null;
  }
}

/** Identities that cannot read the API (the agent's tool-only role) are listed but never offered for sign-in. */
export function canSignIn(identity: Identity): boolean {
  return identity.permissions.includes('read');
}

export function SessionProvider({ children, initialSession }: { children: ReactNode; initialSession?: Session | null }) {
  const [session, setSession] = useState<Session | null>(() => (initialSession !== undefined ? initialSession : loadStored()));
  const [identities, setIdentities] = useState<Identity[]>([]);
  const [identitiesError, setIdentitiesError] = useState<ApiError | null>(null);
  const [signingIn, setSigningIn] = useState(false);
  const [signInError, setSignInError] = useState<ApiError | null>(null);
  const [nonce, setNonce] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    apiRequest<IdentitiesResponse>('/dev/identities', { signal: controller.signal })
      .then((body) => {
        setIdentities(body.identities);
        setIdentitiesError(null);
      })
      .catch((error: unknown) => {
        if (controller.signal.aborted) return;
        setIdentitiesError(toApiError(error));
      });
    return () => controller.abort();
  }, [nonce]);

  const signIn = useCallback(async (userId: string) => {
    setSigningIn(true);
    setSignInError(null);
    try {
      const next = await apiRequest<Session>('/dev/session', { method: 'POST', body: { user_id: userId } });
      setSession(next);
      try {
        window.sessionStorage.setItem(STORAGE_KEY, JSON.stringify(next));
      } catch {
        /* storage is a convenience only */
      }
      return true;
    } catch (error) {
      setSignInError(toApiError(error));
      return false;
    } finally {
      setSigningIn(false);
    }
  }, []);

  const signOut = useCallback(() => {
    setSession(null);
    try {
      window.sessionStorage.removeItem(STORAGE_KEY);
    } catch {
      /* ignore */
    }
  }, []);

  const value = useMemo<SessionState>(() => ({
    session,
    identities,
    identitiesError,
    signingIn,
    signInError,
    signIn,
    signOut,
    can: (permission: string) => Boolean(session?.permissions.includes(permission)),
    reloadIdentities: () => setNonce((n) => n + 1),
  }), [session, identities, identitiesError, signingIn, signInError, signIn, signOut]);

  return <SessionContext.Provider value={value}>{children}</SessionContext.Provider>;
}

export function useSession(): SessionState {
  const value = useContext(SessionContext);
  if (!value) throw new Error('useSession must be used inside <SessionProvider>');
  return value;
}

export const PERMISSIONS = {
  read: 'read',
  proposalCreate: 'proposal:create',
  proposalApprove: 'proposal:approve',
  workflowStart: 'workflow:start',
  researchRun: 'research:run',
  orderCancel: 'order:cancel',
  orderReconcile: 'order:reconcile',
  killSwitch: 'control:kill_switch',
  surveillanceReview: 'surveillance:review',
  auditRead: 'audit:read',
} as const;
