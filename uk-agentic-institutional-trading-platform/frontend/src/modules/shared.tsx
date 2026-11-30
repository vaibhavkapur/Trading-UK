import type { ReactNode } from 'react';
import type { DeskResponse, Json, JsonObject, PortfolioListItem, ResearchRun, ResearchRunError } from '../api/types';
import { DataStamp, Mono, Notice, SyntheticTag } from '../components/ui';
import { shortHash } from '../lib/format';
import type { AsyncState } from '../lib/useApi';
import { useApi } from '../lib/useApi';

export function useDesk(desk: string): AsyncState<DeskResponse> {
  return useApi<DeskResponse>(`/desks/${desk}`);
}

export function isRunError(run: ResearchRun | ResearchRunError | undefined): run is ResearchRunError {
  return Boolean(run && 'error' in run && run.error);
}

export function runOf(desk: DeskResponse, kind: string): ResearchRun | null {
  const run = desk.runs[kind];
  if (!run || isRunError(run)) return null;
  return run;
}

/** A desk run that failed inside the API is reported in place; it is never replaced by placeholder numbers. */
export function RunGuard({ desk, kind, children }: { desk: DeskResponse; kind: string; children: (run: ResearchRun) => ReactNode }) {
  const run = desk.runs[kind];
  if (!run) {
    return <Notice tone="warn" role="alert" title="Missing input:">the API returned no <Mono>{kind}</Mono> run for this desk.</Notice>;
  }
  if (isRunError(run)) {
    return (
      <Notice tone="bad" role="alert" title={`Engine run ${kind} failed:`}>
        <Mono>{run.error.code}</Mono> {run.error.message}
      </Notice>
    );
  }
  return <>{children(run)}</>;
}

export function RunStamp({ run, extra }: { run: ResearchRun; extra?: Array<{ label: string; value: ReactNode }> }) {
  return (
    <DataStamp items={[
      ...(extra ?? []),
      { label: 'Source', value: <>engine <Mono>{run.capability}</Mono> (project {run.project}) <SyntheticTag /></> },
      { label: 'Run', value: <Mono>{run.run_id}</Mono> },
      { label: 'Result hash', value: <span title={run.result_hash}><Mono>{shortHash(run.result_hash)}</Mono></span> },
    ]} />
  );
}

export function obj(value: Json | undefined): JsonObject {
  return typeof value === 'object' && value !== null && !Array.isArray(value) ? value : {};
}

export function arr(value: Json | undefined): Json[] {
  return Array.isArray(value) ? value : [];
}

export function str(value: Json | undefined): string | null {
  return typeof value === 'string' ? value : typeof value === 'number' ? String(value) : null;
}

export function num(value: Json | undefined): number | string | null {
  return typeof value === 'number' || typeof value === 'string' ? value : null;
}

export function strings(value: Json | undefined): string[] {
  return arr(value).filter((item): item is string => typeof item === 'string');
}

export function usePortfolios(): AsyncState<{ items: PortfolioListItem[] }> {
  return useApi<{ items: PortfolioListItem[] }>('/portfolios');
}
