import { useEffect, useId, useState } from 'react';
import type { FormEvent, ReactNode } from 'react';
import { apiRequest, toApiError } from '../api/client';
import type { ApiError } from '../api/client';
import type { DeskResponse, Json, JsonObject, ResearchJob, ResearchKind, ResearchRun } from '../api/types';
import { PERMISSIONS, useSession } from '../auth/SessionContext';
import { LineChart } from '../components/Charts';
import { DataTree } from '../components/DataTree';
import { Table } from '../components/Table';
import { ActionError, Async, BoolBadge, DataStamp, EmptyState, Kv, Mono, NoteList, Notice, PageHeader, Panel, StatusBadge, SyntheticTag } from '../components/ui';
import { useAnnounce } from '../lib/Announcer';
import { formatDate, formatInteger, formatMoney, formatNumber, formatPercentFraction, formatPercentValue, shortHash, toFloat } from '../lib/format';
import { useApi } from '../lib/useApi';
import { RunGuard, arr, num, obj, str, strings, useDesk } from './shared';

const TERMINAL = new Set(['SUCCEEDED', 'FAILED', 'CANCELLED']);

// ---------------------------------------------------------------- job runner

function describeParameters(kind: ResearchKind): string {
  const props = kind.parameters.properties ?? {};
  const names = Object.keys(props);
  if (names.length === 0) return 'none';
  return names.map((name) => {
    const def = props[name]?.default;
    return def === undefined || def === null ? name : `${name}=${JSON.stringify(def)}`;
  }).join(', ');
}

function JobRunner({ kinds }: { kinds: ResearchKind[] }) {
  const { can, session } = useSession();
  const announce = useAnnounce();
  const [kind, setKind] = useState(kinds[0]?.kind ?? '');
  const [parameters, setParameters] = useState('{}');
  const [parseError, setParseError] = useState<string | null>(null);
  const [job, setJob] = useState<ResearchJob | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [polls, setPolls] = useState(0);
  const kindId = useId();
  const paramsId = useId();
  const errId = useId();
  const allowed = can(PERMISSIONS.researchRun);
  const token = session?.token ?? null;
  const jobId = job?.job_id ?? null;
  const status = job?.status ?? null;

  useEffect(() => {
    // bounded polling: at most 90 polls (about 90 s), stopping on a terminal status
    if (!jobId || !status || TERMINAL.has(status) || polls >= 90) return;
    const id = window.setTimeout(() => {
      apiRequest<ResearchJob>(`/research/runs/${encodeURIComponent(jobId)}`, { token })
        .then((next) => {
          setJob(next);
          if (TERMINAL.has(next.status)) announce(`Research job ${next.job_id} ${next.status}.`);
        })
        .catch((err: unknown) => setError(toApiError(err)))
        .finally(() => setPolls((n) => n + 1));
    }, 1000);
    return () => window.clearTimeout(id);
  }, [jobId, status, polls, token, announce]);

  async function submit(event: FormEvent) {
    event.preventDefault();
    let parsed: unknown;
    try {
      parsed = JSON.parse(parameters || '{}');
    } catch {
      setParseError('Parameters must be a JSON object, for example {} or {"strategy": "momentum_trend"}.');
      return;
    }
    if (typeof parsed !== 'object' || parsed === null || Array.isArray(parsed)) {
      setParseError('Parameters must be a JSON object.');
      return;
    }
    setParseError(null);
    setSubmitting(true);
    setError(null);
    setJob(null);
    setPolls(0);
    try {
      const created = await apiRequest<ResearchJob>('/research/runs', { method: 'POST', token, body: { kind, parameters: parsed } });
      setJob(created);
      announce(`Research job ${created.job_id} accepted with status ${created.status}.`);
    } catch (err) {
      setError(toApiError(err));
    } finally {
      setSubmitting(false);
    }
  }

  const selected = kinds.find((k) => k.kind === kind);
  const running = Boolean(job && !TERMINAL.has(job.status));
  return (
    <Panel title="Run a research job" wide note="Jobs run the sibling engines on their own synthetic fixtures. The API answers 202 and the job is polled until it finishes.">
      {!allowed ? <Notice tone="warn" title="Run disabled:">your role (<code>{session?.role}</code>) does not hold <code>{PERMISSIONS.researchRun}</code>.</Notice> : null}
      <form className="form" onSubmit={(e) => { void submit(e); }} noValidate>
        <fieldset disabled={!allowed || submitting || running}>
          <legend className="sr-only">Research job</legend>
          <label htmlFor={kindId}>Research kind</label>
          <select id={kindId} value={kind} onChange={(e) => setKind(e.target.value)}>
            {kinds.map((k) => <option key={k.kind} value={k.kind}>{k.kind} — project {k.project}</option>)}
          </select>
          {selected ? <p className="field-hint">{selected.description}. Parameters: {describeParameters(selected)}.</p> : null}
          <label htmlFor={paramsId}>Parameters (JSON object; {'{}'} uses the engine defaults)</label>
          <textarea id={paramsId} rows={3} className="mono" spellCheck={false} value={parameters} onChange={(e) => setParameters(e.target.value)} aria-invalid={parseError !== null} aria-describedby={parseError ? errId : undefined} />
          {parseError ? <p id={errId} className="field-error" role="alert">{parseError}</p> : null}
          <div className="btn-row">
            <button type="submit" className="btn btn-primary">{submitting ? 'Submitting…' : running ? 'Job running…' : 'Run job'}</button>
          </div>
        </fieldset>
      </form>
      <ActionError error={error} />
      {job ? (
        <div role="status" aria-live="polite" className="job">
          <Kv columns={2} rows={[
            ['Job', <Mono key="v">{job.job_id}</Mono>],
            ['Status', <span key="v" data-testid="job-status"><StatusBadge status={job.status} /></span>],
            ['Kind', job.kind],
            ['Requested by', <Mono key="v">{job.requested_by}</Mono>],
            ['Run', job.run_id ? <Mono key="v">{job.run_id}</Mono> : 'pending'],
            ['Result hash', job.result_hash ? <Mono key="v" wrap>{job.result_hash}</Mono> : 'pending'],
          ]} />
          {running ? <p className="muted"><span className="spinner" aria-hidden="true" /> Polling every second ({polls} of 90 polls used)…</p> : null}
          {!TERMINAL.has(job.status) && polls >= 90 ? <Notice tone="warn" role="alert">Polling stopped after 90 attempts; the job is still {job.status}.</Notice> : null}
          {job.error ? <Notice tone="bad" role="alert" title="Job error:">{typeof job.error === 'string' ? job.error : `${job.error.code}: ${job.error.message}`}</Notice> : null}
          {job.run ? (
            <details className="tree-details">
              <summary>Result of {job.run.run_id}</summary>
              <DataTree value={job.run.result} collapseFrom={1} />
            </details>
          ) : null}
        </div>
      ) : null}
    </Panel>
  );
}

// ---------------------------------------------------------------- side-by-side results

interface MetricRow {
  label: string;
  value: ReactNode;
}

function period(start: Json | undefined, end: Json | undefined): string {
  const a = str(start);
  const b = str(end);
  return a && b ? `${formatDate(a)} → ${formatDate(b)}` : 'not reported';
}

function netMetrics(kind: string, result: JsonObject): MetricRow[] {
  const results = obj(result.results);
  if (kind === 'ftse100_backtest') {
    const oos = obj(results.out_of_sample);
    const net = obj(obj(oos.net).metrics);
    const costs = obj(obj(oos.net).costs_gbp);
    const bench = obj(obj(oos.benchmark).metrics);
    const vs = obj(oos.versus_benchmark);
    return [
      { label: 'Out-of-sample net return', value: formatPercentFraction(num(net.total_return), 2, { signed: true }) },
      { label: 'Net CAGR', value: formatPercentFraction(num(net.cagr), 2, { signed: true }) },
      { label: 'Net Sharpe ratio', value: formatNumber(num(net.sharpe_ratio), 2) },
      { label: 'Max drawdown', value: formatPercentFraction(num(net.max_drawdown), 2) },
      { label: 'All-in costs (out of sample)', value: formatMoney(num(costs.all_in), 'GBP') },
      { label: 'of which SDRT stamp duty', value: formatMoney(num(costs.sdrt_stamp_duty), 'GBP') },
      { label: 'Fills (out of sample)', value: formatInteger(num(costs.fills)) },
      { label: `Benchmark return (${str(obj(oos.benchmark).name) ?? 'benchmark'})`, value: formatPercentFraction(num(bench.total_return), 2, { signed: true }) },
      { label: 'Excess total return vs benchmark', value: formatPercentFraction(num(vs.excess_total_return), 2, { signed: true }) },
    ];
  }
  if (kind === 'ftse250_pairs') {
    const oos = obj(results.out_of_sample);
    return [
      { label: 'Net P&L (out of sample)', value: formatMoney(num(oos.net_pnl_gbp), 'GBP', 2, { signed: true }) },
      { label: 'Gross P&L', value: formatMoney(num(oos.gross_pnl_gbp), 'GBP', 2, { signed: true }) },
      { label: 'Transaction costs', value: formatMoney(num(oos.transaction_costs_gbp), 'GBP') },
      { label: 'Borrow costs', value: formatMoney(num(oos.borrow_costs_gbp), 'GBP') },
      { label: 'Total return', value: formatPercentValue(num(oos.total_return_pct), 4, { signed: true }) },
      { label: 'Annualised Sharpe', value: formatNumber(num(oos.annualized_sharpe), 4) },
      { label: 'Max drawdown', value: formatPercentValue(num(oos.max_drawdown_pct), 4) },
      { label: 'Trades', value: formatInteger(num(oos.total_trades)) },
      { label: 'Win rate', value: formatPercentValue(num(oos.win_rate_pct), 2) },
    ];
  }
  if (kind === 'gbp_fx_strategy') {
    const perf = obj(results.performance);
    const pnl = obj(results.pnl_gbp);
    const costs = obj(results.costs_gbp);
    const wf = obj(results.walk_forward);
    return [
      { label: 'Net P&L', value: formatMoney(num(pnl.net_pnl), 'GBP', 2, { signed: true }) },
      { label: 'Total return', value: formatPercentFraction(num(perf.total_return), 2, { signed: true }) },
      { label: 'Sharpe ratio', value: formatNumber(num(perf.sharpe_ratio), 2) },
      { label: 'Max drawdown', value: formatPercentFraction(num(perf.max_drawdown), 2) },
      { label: 'Spread + slippage cost', value: formatMoney(num(costs.transaction_cost), 'GBP') },
      { label: 'Financing / rollover P&L', value: formatMoney(num(costs.financing_rollover_pnl), 'GBP', 2, { signed: true }) },
      { label: 'Trades', value: formatInteger(num(perf.trade_count)) },
      { label: 'Walk-forward stitched OOS return', value: formatPercentFraction(num(wf.stitched_oos_return), 2, { signed: true }) },
      { label: 'Walk-forward stitched OOS Sharpe', value: formatNumber(num(wf.stitched_oos_sharpe), 2) },
    ];
  }
  if (kind === 'eu_arbitrage_sensitivity') {
    return arr(results.comparisons).map(obj).map((c) => ({
      label: `${str(c.scenario) ?? ''} · fee ×${str(c.fee_multiplier) ?? '?'}`,
      value: <>{formatMoney(num(c.realized_net_pnl_eur_at_lowest_latency), 'EUR', 2, { signed: true })} at {formatInteger(num(c.lowest_latency_us))} µs → {formatMoney(num(c.realized_net_pnl_eur_at_highest_latency), 'EUR', 2, { signed: true })} at {formatInteger(num(c.highest_latency_us))} µs</>,
    }));
  }
  return [];
}

function StrategyCard({ kind, run }: { kind: string; run: ResearchRun }) {
  const result = run.result;
  const results = obj(result.results);
  const curve = kind === 'ftse250_pairs' ? arr(results.equity_curve) : [];
  const points = curve.flatMap((row) => (Array.isArray(row) && typeof row[0] === 'string' && typeof row[1] === 'string'
    ? [{ label: formatDate(row[0]), value: toFloat(row[1]), display: formatMoney(row[1], 'GBP') }] : []));
  const metrics = netMetrics(kind, result);
  const universe = arr(result.universe);
  return (
    <article className="strategy-card" aria-label={`Strategy ${kind}`}>
      <div className="card-head">
        <h3>{str(result.strategy) ?? kind}</h3>
        <span className="muted"><code>{kind}</code> · project {run.project} <SyntheticTag /></span>
      </div>
      <DataStamp items={[
        { label: 'Train period', value: period(result.train_start, result.train_end) },
        { label: 'Test period (held out)', value: period(result.test_start, result.test_end) },
        { label: 'Universe', value: universe.length ? `${universe.length} names` : (strings(result.scenarios).join(', ') || 'see result') },
        { label: 'Seed', value: str(result.seed) ?? 'n/a' },
        { label: 'Currency', value: str(result.reporting_currency) ?? 'GBP' },
        { label: 'Dataset hash', value: <span title={str(result.dataset_hash) ?? ''}><Mono>{shortHash(str(result.dataset_hash))}</Mono></span> },
      ]} />
      <h4>Net metrics (after costs)</h4>
      {metrics.length === 0 ? <p className="muted">No headline metrics mapped for this engine; see the full result.</p> : (
        <dl className="kv kv-1 kv-tight">
          {metrics.map((m) => <div key={m.label}><dt>{m.label}</dt><dd className="num">{m.value}</dd></div>)}
        </dl>
      )}
      {points.length > 1 ? <LineChart title="Out-of-sample equity curve" measure="account equity, GBP" points={points} /> : null}
      <h4>Cost model</h4>
      {result.cost_model ? <DataTree value={result.cost_model} collapseFrom={0} /> : <p className="muted">Costs are simulation parameters for this engine (see parameters in the full result).</p>}
      <NoteList title="Limitations" items={strings(result.limitations)} />
      <NoteList title="Assumptions" items={strings(result.assumptions)} />
      {str(result.disclaimer) ? <p className="muted">{str(result.disclaimer)}</p> : null}
      <details className="tree-details">
        <summary>Full engine result</summary>
        <DataTree value={result} omit={['limitations', 'assumptions', 'cost_model']} collapseFrom={0} />
      </details>
    </article>
  );
}

function LeakageCheck({ title, run, flags }: { title: string; run: ResearchRun; flags: string[] }) {
  const r = run.result;
  const passed = r.passed === true;
  return (
    <article className="strategy-card" aria-label={title}>
      <div className="card-head">
        <h3>{title}</h3>
        <span data-testid={`leak-${run.kind}`}><StatusBadge status={passed ? 'PASSED' : 'FAILED'} tone={passed ? 'good' : 'bad'} /></span>
      </div>
      <p className="muted"><code>{run.kind}</code> · project {run.project} · cut-off {formatDate(str(r.cutoff) ?? str(r.cut_off))} · dataset <Mono>{shortHash(str(r.dataset_hash))}</Mono></p>
      <Table
        caption={`${title}: checks`}
        hideCaption
        dense
        rows={flags.filter((flag) => flag in r)}
        rowKey={(flag) => flag}
        columns={[
          { key: 'flag', header: 'Check', rowHeader: true, cell: (flag) => flag.replace(/_/g, ' ') },
          { key: 'value', header: 'Result', cell: (flag) => <BoolBadge value={r[flag] === true} yes="PASSED" no="FAILED" /> },
        ]}
      />
      <details className="tree-details">
        <summary>Control and perturbation details</summary>
        <DataTree value={{ control: r.control ?? null, perturbation: r.perturbation ?? null, signals_at_cutoff_unchanged_by_strategy: r.signals_at_cutoff_unchanged_by_strategy ?? null }} collapseFrom={2} />
      </details>
    </article>
  );
}

const STRATEGY_KINDS = ['ftse100_backtest', 'ftse250_pairs', 'gbp_fx_strategy', 'eu_arbitrage_sensitivity'];

function DeskResults({ desk }: { desk: DeskResponse }) {
  return (
    <>
      <Panel title="Strategy results, side by side" wide note="Each engine runs on its own synthetic fixture, universe and date range. They are shown side by side for inspection — this is not a ranking and no strategy is recommended.">
        <div className="card-grid">
          {STRATEGY_KINDS.map((kind) => (
            <RunGuard key={kind} desk={desk} kind={kind}>{(run) => <StrategyCard kind={kind} run={run} />}</RunGuard>
          ))}
        </div>
      </Panel>
      <Panel title="Leakage checks" wide note="Two proofs that later data cannot change earlier results: future data is perturbed after a cut-off and the pre-cut-off outputs must be identical.">
        <div className="card-grid">
          <RunGuard desk={desk} kind="ftse100_point_in_time_check">
            {(run) => <LeakageCheck title="Point-in-time check (FTSE 100 backtest)" run={run} flags={['passed', 'signals_unchanged', 'results_unchanged', 'universe_unchanged', 'perturbation_effective']} />}
          </RunGuard>
          <RunGuard desk={desk} kind="ftse250_training_only_check">
            {(run) => <LeakageCheck title="Training-only selection check (FTSE 250 pairs)" run={run} flags={['passed', 'selection_unchanged', 'rolling_estimates_unchanged']} />}
          </RunGuard>
        </div>
      </Panel>
    </>
  );
}

export function StrategyLab() {
  const kinds = useApi<{ items: ResearchKind[] }>('/research/kinds');
  const desk = useDesk('strategy-lab');
  return (
    <>
      <PageHeader title="Strategy Lab" lede="Research engines, net-of-cost backtests with held-out test periods, and leakage checks. Synthetic backtests are not evidence of future returns." />
      <div className="grid">
        <Panel title="Research kinds" wide>
          <Async state={kinds} label="research kinds" isEmpty={(d) => d.items.length === 0} empty={<EmptyState title="The API lists no research kinds." />}>
            {(data) => (
              <Table
                caption={`Research kinds (${data.items.length})`}
                hideCaption
                dense
                rows={data.items}
                rowKey={(k) => k.kind}
                columns={[
                  { key: 'kind', header: 'Kind', rowHeader: true, cell: (k) => <Mono>{k.kind}</Mono> },
                  { key: 'project', header: 'Project', numeric: true, cell: (k) => String(k.project) },
                  { key: 'cap', header: 'Engine', cell: (k) => k.capability },
                  { key: 'desc', wrap: true, header: 'Description', cell: (k) => k.description },
                  { key: 'params', wrap: true, header: 'Parameters (defaults)', cell: (k) => <span className="mono mono-wrap">{describeParameters(k)}</span> },
                ]}
              />
            )}
          </Async>
        </Panel>
        {kinds.data && kinds.data.items.length > 0 ? <JobRunner kinds={kinds.data.items} /> : null}
      </div>
      <Async state={desk} label="strategy results" hint="The first load runs four backtests and can take 5–8 seconds.">
        {(data) => <div className="grid"><DeskResults desk={data} /></div>}
      </Async>
    </>
  );
}
