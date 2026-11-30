import { createContext, useContext } from 'react';
import type { ReactNode } from 'react';
import type { ApiError } from '../api/client';
import type { Health } from '../api/types';
import { useApi } from './useApi';

export interface SystemState {
  health: Health | null;
  healthError: ApiError | null;
  healthLoading: boolean;
  reloadHealth: () => void;
}

const SystemContext = createContext<SystemState>({ health: null, healthError: null, healthLoading: false, reloadHealth: () => undefined });

/** Backend health, scenario clock and kill-switch state for the persistent shell (polled, unauthenticated). */
export function SystemProvider({ children, pollMs = 10000 }: { children: ReactNode; pollMs?: number }) {
  const state = useApi<Health>('/health', { anonymous: true, pollMs });
  return (
    <SystemContext.Provider value={{ health: state.data, healthError: state.error, healthLoading: state.loading, reloadHealth: state.reload }}>
      {children}
    </SystemContext.Provider>
  );
}

export function useSystem(): SystemState {
  return useContext(SystemContext);
}
