import { useId, useState } from 'react';
import type { FormEvent } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { apiRequest, toApiError } from '../api/client';
import type { ApiError } from '../api/client';
import type { AgentOutput, Json, Page, Workflow, WorkflowListItem } from '../api/types';
import { PERMISSIONS, useSession } from '../auth/SessionContext';
import { DataTree } from '../components/DataTree';
import { Table } from '../components/Table';
import { ActionError, Async, Chips, DataStamp, EmptyState, Kv, Mono, NoteList, Notice, PageHeader, Panel, StatusBadge } from '../components/ui';
import { useAnnounce } from '../lib/Announcer';
import { formatLondon, formatMoney, formatPrice, formatQuantity } from '../lib/format';
import { useSystem } from '../lib/SystemContext';
import { useApi } from '../lib/useApi';
import { failingFindings } from './Compliance';
import { arr, obj, str, strings, usePortfolios } from './shared';

/**
 * Default request text of the golden scenario (fixtures/scenarios/golden.json, "request").
 * The API does not expose scenario defaults, so the text is repeated here; it is only a prefill.
 */
export const DEFAULT_REQUEST = "Analyse the portfolio's UK equity, gilt, FX and derivatives exposure. Compare cost-aware candidate strategies, propose a rebalance within the configured limits, and prepare a paper order for independent approval.";

const SCENARIOS = [
  { id: 'golden', label: 'golden — multi-asset research to an approval-gated paper order' },
  { id: 'adversarial', label: 'adversarial — hostile research content and an over-limit proposal' },
];

/** Output display order: plan first, summary last. */
const OUTPUT_ORDER = ['ResearchPlan', 'MarketBrief', 'ResearchBrief', 'StrategyComparison', 'DerivativesAnalysis', 'FixedIncomeAnalysis', 'RebalanceProposal', 'RiskExplanation', 'ExecutionPlan', 'ComplianceExplanation', 'WorkflowSummary'];
const COMMON_KEYS = ['role', 'observed', 'assumptions', 'interpretations', 'missing_inputs', 'evidence_ids', 'abstained', 'abstain_reason'];

function StartForm({ onStarted }: { onStarted: (workflow: Workflow) => void }) {
  const { can, session } = useSession();
  const announce = useAnnounce();
  const { reloadHealth } = useSystem();
  const portfolios = usePortfolios();
  const [request, setRequest] = useState(DEFAULT_REQUEST);
  const [scenario, setScenario] = useState('golden');
  const [portfolioId, setPortfolioId] = useState('');
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<ApiError | null>(null);
  const requestId = useId();
  const scenarioId = useId();
  const portfolioSelectId = useId();
  const allowed = can(PERMISSIONS.workflowStart);
  const options = portfolios.data?.items ?? [];
  const portfolio = options.find((p) => p.portfolio_id === portfolioId) ?? options[0];

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!allowed || !portfolio || !request.trim()) return;
    setPending(true);
    setError(null);
    announce('Copilot workflow started. Research roles are running; this takes several seconds.');
    try {
      const workflow = await apiRequest<Workflow>('/workflows', {
        method: 'POST',
        token: session?.token,
        body: { request: request.trim(), account_id: portfolio.account_id, portfolio_id: portfolio.portfolio_id, scenario },
      });
      announce(`Workflow ${workflow.workflow_id} finished research with state ${workflow.state}.`);
      reloadHealth();
      onStarted(workflow);
    } catch (err) {
      setError(toApiError(err));
      announce('The copilot workflow failed to start.');
    } finally {
      setPending(false);
    }
  }

  return (
    <Panel title="New research request" note="The request is planned by a deterministic keyword planner and answered by role-scoped agents with read-only tools over synthetic fixtures.">
      {!allowed ? (
        <Notice tone="warn" title="Start disabled:">your role (<code>{session?.role}</code>) does not hold <code>{PERMISSIONS.workflowStart}</code>. You can still read earlier runs.</Notice>
      ) : null}
      <form className="form" onSubmit={(e) => { void submit(e); }}>
        <fieldset disabled={!allowed || pending}>
          <legend className="sr-only">Research request</legend>
          <label htmlFor={requestId}>Research request</label>
          <textarea id={requestId} rows={4} maxLength={4000} value={request} onChange={(e) => setRequest(e.target.value)} required />
          <div className="form-row">
            <div className="field">
              <label htmlFor={portfolioSelectId}>Portfolio / account</label>
              <select id={portfolioSelectId} value={portfolio?.portfolio_id ?? ''} onChange={(e) => setPortfolioId(e.target.value)}>
                {options.length === 0 ? <option value="">No portfolio available for this identity</option> : null}
                {options.map((p) => <option key={p.portfolio_id} value={p.portfolio_id}>{p.portfolio_id} / {p.account_id}</option>)}
              </select>
            </div>
            <div className="field">
              <label htmlFor={scenarioId}>Scenario fixture</label>
              <select id={scenarioId} value={scenario} onChange={(e) => setScenario(e.target.value)}>
                {SCENARIOS.map((s) => <option key={s.id} value={s.id}>{s.label}</option>)}
              </select>
            </div>
          </div>
          <div className="btn-row">
            <button type="submit" className="btn btn-primary" disabled={!portfolio || !request.trim()}>{pending ? 'Running research roles…' : 'Start copilot workflow'}</button>
            <button type="button" className="btn" onClick={() => setRequest(DEFAULT_REQUEST)}>Reset to default request</button>
          </div>
        </fieldset>
      </form>
      {pending ? (
        <div className="state state-loading" role="status" aria-live="polite">
          <span className="spinner" aria-hidden="true" />
          <span>Running research roles and the policy gate… this usually takes 3–9 seconds.</span>
        </div>
      ) : null}
      <ActionError error={error} />
    </Panel>
  );
}

function OutputCard({ name, output }: { name: string; output: AgentOutput }) {
  const typed: { [key: string]: Json } = {};
  for (const [key, value] of Object.entries(output)) if (!COMMON_KEYS.includes(key)) typed[key] = value;
  return (
    <article className="output-card" aria-label={`${name} output`}>
      <div className="card-head">
        <h3>{name}</h3>
        <span className="muted">role <code>{output.role}</code></span>
        {output.abstained ? <StatusBadge status="ABSTAINED" tone="warn" /> : <StatusBadge status="ANSWERED" tone="good" />}
      </div>
      <div className="output-grid">
        <NoteList title="Observed" items={output.observed} emptyText="Nothing observed directly." />
        <NoteList title="Assumptions" items={output.assumptions} emptyText="No assumptions stated." />
        <NoteList title="Interpretations" items={output.interpretations} emptyText="No interpretation offered." />
        <NoteList title="Missing inputs" items={output.missing_inputs} emptyText="No missing inputs reported." tone={output.missing_inputs.length ? 'warn' : undefined} />
        <div className="note-list">
          <h3>Abstentions <span className="count">({output.abstained ? 1 : 0})</span></h3>
          {output.abstained ? <p><strong>Abstained:</strong> {output.abstain_reason ?? 'no reason given'}</p> : <p className="muted">The role did not abstain.</p>}
        </div>
        <div className="note-list">
          <h3>Evidence ids <span className="count">({output.evidence_ids.length})</span></h3>
          <Chips items={output.evidence_ids} empty="No evidence cited." />
        </div>
      </div>
      <details className="tree-details">
        <summary>Typed fields ({Object.keys(typed).length})</summary>
        <DataTree value={typed} collapseFrom={0} />
      </details>
    </article>
  );
}

export function WorkflowView({ workflow }: { workflow: Workflow }) {
  const plan = workflow.outputs.ResearchPlan;
  const steps = arr(plan?.steps).map(obj);
  const names = [...OUTPUT_ORDER.filter((n) => workflow.outputs[n]), ...Object.keys(workflow.outputs).filter((n) => !OUTPUT_ORDER.includes(n))];
  const proposal = workflow.proposal;
  const agent = workflow.agent;
  return (
    <>
      <Panel title="Workflow" wide>
        <DataStamp items={[
          { label: 'State', value: <span data-testid="workflow-state"><StatusBadge status={workflow.state} /></span> },
          { label: 'Workflow', value: <Mono>{workflow.workflow_id}</Mono> },
          { label: 'Started', value: formatLondon(workflow.created_at) },
          { label: 'Updated', value: formatLondon(workflow.updated_at) },
          { label: 'Scenario', value: workflow.scenario_id },
          { label: 'Mode', value: <StatusBadge status={workflow.mode} tone="info" /> },
        ]} />
        {workflow.summary ? (
          <Notice tone="info" title="Summary (written when research finished; see State for the current state):">
            {workflow.summary.headline} <strong>Next human action:</strong> {workflow.summary.next_human_action}.
          </Notice>
        ) : null}
        <p><strong>Request:</strong> {workflow.request}</p>
        {agent ? (
          <Kv columns={3} rows={[
            ['Planner / provider', agent.provider],
            ['Tool calls', <span key="v" data-testid="tool-calls">{String(agent.tool_calls)}</span>],
            ['Tool calls denied', String(agent.tool_calls_denied)],
            ['Tool errors', String(agent.tool_errors.length)],
            ['Roles run', agent.roles.join(', ')],
            ['Evidence items', String(agent.evidence_ids.length)],
            ['Excluded evidence', String(agent.excluded_evidence.length)],
            ['Model fallbacks', String(agent.model_fallbacks.length)],
            ['Run hash', <Mono key="v" wrap>{agent.run_hash}</Mono>],
          ]} />
        ) : <EmptyState title="No agent run is recorded for this workflow." />}
        {agent && (agent.tool_errors.length > 0 || agent.excluded_evidence.length > 0 || Object.keys(agent.abstentions).length > 0) ? (
          <details className="tree-details" open>
            <summary>Tool errors, excluded evidence and abstentions</summary>
            <DataTree value={{ tool_errors: agent.tool_errors, excluded_evidence: agent.excluded_evidence, abstentions: agent.abstentions }} collapseFrom={2} />
          </details>
        ) : null}
      </Panel>

      <Panel title="Plan" wide note={plan ? `Supervisor plan: ${String(plan.request_summary ?? '')}` : undefined}>
        {steps.length === 0 ? <EmptyState title="No plan steps were returned." /> : (
          <Table
            caption={`Research plan (${steps.length} steps, max ${String(plan?.max_tool_calls ?? '?')} tool calls)`}
            dense
            rows={steps}
            rowKey={(s, i) => `${String(s.role)}-${i}`}
            columns={[
              { key: 'n', header: '#', numeric: true, cell: (_s, i) => String(i + 1) },
              { key: 'role', header: 'Role', rowHeader: true, cell: (s) => <code>{str(s.role)}</code> },
              { key: 'objective', wrap: true, header: 'Objective', cell: (s) => str(s.objective) },
              { key: 'tools', wrap: true, header: 'Read-only tools', cell: (s) => <Chips items={strings(s.tools)} /> },
            ]}
          />
        )}
      </Panel>

      <Panel title="Resulting proposal" wide note="The copilot stops here. It cannot approve or execute; an independent human approver decides on the exact hash.">
        {proposal ? (
          <>
            <Kv columns={2} rows={[
              ['Proposal', <Mono key="v">{proposal.proposal.proposal_id}</Mono>],
              ['Status', <span key="v" data-testid="copilot-proposal-status"><StatusBadge status={proposal.status} /></span>],
              ['Terms', proposal.proposal.legs.map((leg) => `${leg.side} ${formatQuantity(leg.quantity)} ${leg.instrument_id} ${leg.order_type}${leg.limit_price ? ` @ ${formatPrice(leg.limit_price, leg.quote_unit)}` : ''}`).join('; ')],
              ['Estimated notional', formatMoney(proposal.proposal.estimated_notional_base, 'GBP')],
              ['Estimated explicit costs', formatMoney(proposal.proposal.estimated_costs_base, 'GBP')],
              ['Proposal hash', <Mono key="v" wrap>{proposal.proposal_hash}</Mono>],
            ]} />
            {failingFindings(proposal.policy_decisions).length > 0 ? (
              <Notice tone="bad" title="Policy gate failed:">
                {failingFindings(proposal.policy_decisions).map((f) => f.reason_code).join(', ')}
              </Notice>
            ) : null}
            <p className="btn-row">
              <Link className="btn btn-primary" to={`/compliance/proposals/${encodeURIComponent(proposal.proposal.proposal_id)}`} data-testid="review-link">
                {proposal.status === 'AWAITING_APPROVAL' ? 'Go to approval review' : 'Open proposal review'}
              </Link>
              <Link className="btn" to={`/audit/evidence/${encodeURIComponent(workflow.workflow_id)}`}>Evidence package</Link>
            </p>
          </>
        ) : <EmptyState title="This workflow produced no proposal.">The roles may have abstained or the request did not call for a trade.</EmptyState>}
      </Panel>

      <Panel title="Role outputs" wide note="Each role's typed output, separated into what was observed, what was assumed, what is interpretation, which inputs were missing, and any abstention.">
        {names.length === 0 ? <EmptyState title="No role outputs were returned." /> : names.map((name) => {
          const output = workflow.outputs[name];
          return output ? <OutputCard key={name} name={name} output={output} /> : null;
        })}
      </Panel>

      <Panel title="State trail" wide>
        {workflow.trail.length === 0 ? <EmptyState title="No state transitions recorded yet." /> : (
          <Table
            caption="Workflow state transitions"
            hideCaption
            dense
            rows={workflow.trail}
            rowKey={(t, i) => `${t.at}-${i}`}
            columns={[
              { key: 'at', header: 'When', cell: (t) => formatLondon(t.at) },
              { key: 'from', header: 'From', cell: (t) => t.from },
              { key: 'to', header: 'To', rowHeader: true, cell: (t) => <StatusBadge status={t.to} /> },
              { key: 'actor', header: 'Actor', cell: (t) => <Mono>{t.actor}</Mono> },
              { key: 'reason', wrap: true, header: 'Reason', cell: (t) => t.reason },
            ]}
          />
        )}
      </Panel>
    </>
  );
}

export function Copilot() {
  const [params, setParams] = useSearchParams();
  const list = useApi<Page<WorkflowListItem>>('/workflows?limit=50');
  const [fresh, setFresh] = useState<Workflow | null>(null);
  const selectedId = params.get('wf') ?? fresh?.workflow_id ?? null;
  const detail = useApi<Workflow>(selectedId && selectedId !== fresh?.workflow_id ? `/workflows/${encodeURIComponent(selectedId)}` : null);
  const workflow = selectedId && selectedId === fresh?.workflow_id ? fresh : detail.data;

  function select(id: string) {
    const next = new URLSearchParams(params);
    next.set('wf', id);
    setParams(next, { replace: true });
  }

  return (
    <>
      <PageHeader title="AI Copilot" lede="Research assistant for the paper portfolio. It plans, reads fixtures through read-only tools, and drafts a proposal." />
      <Notice tone="warn" title="The copilot proposes; it cannot execute.">
        It has no approval and no execution permission. A proposal becomes a paper order only after an independent human approver approves the exact proposal hash.
      </Notice>
      <div className="grid">
        <StartForm onStarted={(wf) => { setFresh(wf); select(wf.workflow_id); list.reload(); }} />
        <Panel title="Earlier workflows">
          <Async state={list} label="workflows" isEmpty={(page) => page.items.length === 0} empty={<EmptyState title="No workflows yet.">Start a research request to create the first one.</EmptyState>}>
            {(page) => (
              <Table
                caption={`Workflows (${page.total})`}
                hideCaption
                dense
                rows={page.items}
                rowKey={(w) => w.workflow_id}
                columns={[
                  { key: 'id', header: 'Workflow', rowHeader: true, cell: (w) => <button type="button" className="link-button" aria-current={w.workflow_id === selectedId ? 'true' : undefined} onClick={() => select(w.workflow_id)}>{w.workflow_id}</button> },
                  { key: 'state', header: 'State', cell: (w) => <StatusBadge status={w.state} /> },
                  { key: 'by', header: 'Started by', cell: (w) => <Mono>{w.created_by}</Mono> },
                  { key: 'at', header: 'Started', cell: (w) => formatLondon(w.created_at) },
                  { key: 'scenario', header: 'Scenario', cell: (w) => w.scenario_id },
                ]}
              />
            )}
          </Async>
        </Panel>
      </div>
      {selectedId ? (
        workflow ? <div className="grid"><WorkflowView workflow={workflow} /></div> : <Async state={detail} label="workflow">{() => null}</Async>
      ) : (
        <EmptyState title="No workflow selected.">Start a request above, or pick an earlier workflow.</EmptyState>
      )}
    </>
  );
}
