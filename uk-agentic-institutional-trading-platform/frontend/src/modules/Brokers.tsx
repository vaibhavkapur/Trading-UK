import { useState } from 'react';
import { Link } from 'react-router-dom';
import type { BrokersResponse, CapabilitiesResponse, CapabilityProject } from '../api/types';
import { Table } from '../components/Table';
import { Async, BoolBadge, Chips, DataStamp, EmptyState, Kv, Mono, NoteList, Notice, PageHeader, Panel, StatusBadge, SyntheticTag } from '../components/ui';
import { formatLondon } from '../lib/format';
import { useApi } from '../lib/useApi';

function BrokerCards({ data }: { data: BrokersResponse }) {
  return (
    <div className="card-grid">
      {data.brokers.map((broker) => (
        <article key={broker.broker_id} className="broker-card" aria-label={`Broker ${broker.broker_id}`}>
          <div className="card-head">
            <h3>{broker.constraints.display_name ?? broker.broker_id}</h3>
            <StatusBadge status="MOCK CONNECTION" tone="warn" title={data.connection} />
          </div>
          <Kv rows={[
            ['Broker id', <Mono key="v">{broker.broker_id}</Mono>],
            ['Simulated account', <Mono key="v">{broker.account_alias}</Mono>],
            ['Mode', <StatusBadge key="v" status={broker.mode} tone="info" />],
            ['Verification', <StatusBadge key="v" status={broker.verification_status} />],
            ['Asset classes', broker.asset_classes.join(', ')],
            ['Venues', broker.venues.join(', ')],
            ['Order types', broker.order_types.join(', ')],
            ['Partial fills', <BoolBadge key="v" value={broker.supports_partial_fills} yes="SUPPORTED" no="UNSUPPORTED" />],
            ['Streaming', <BoolBadge key="v" value={broker.supports_streaming} yes="SUPPORTED" no="UNSUPPORTED" noTone="neutral" />],
            ...Object.entries(broker.constraints).filter(([key]) => key !== 'display_name').map(([key, value]) => [key.replace(/_/g, ' '), value] as [string, string]),
          ]} />
          <div className="note-list note-list-bad">
            <h3>Explicitly unsupported <span className="count">({broker.unsupported.length})</span></h3>
            <Chips items={broker.unsupported} empty="Nothing listed as unsupported." />
          </div>
        </article>
      ))}
    </div>
  );
}

function ProjectDetail({ project }: { project: CapabilityProject }) {
  return (
    <details className="tree-details">
      <summary>{project.operations.length} operations · {project.limitations.length} limitations</summary>
      <p><strong>Operations:</strong> {project.operations.join(', ') || 'none'}</p>
      <NoteList title="Limitations" items={project.limitations} />
    </details>
  );
}

export function BrokerManagement() {
  const brokers = useApi<BrokersResponse>('/brokers');
  const capabilities = useApi<CapabilitiesResponse>('/capabilities');
  const [status, setStatus] = useState('ALL');
  return (
    <>
      <PageHeader title="Broker Management" lede="Five simulated broker adapters, their capabilities and explicit gaps, reconciliation health, and the capability registry of the thirty integrated projects." />
      <Notice tone="warn" title="No broker is connected.">
        Every broker here is an in-process simulator. “Fixture-verified” means an adapter passed its offline fixtures; it never implies broker connectivity.
      </Notice>
      <div className="grid">
        <Panel title="Simulated brokers" wide>
          <Async state={brokers} label="brokers" isEmpty={(d) => d.brokers.length === 0} empty={<EmptyState title="The API lists no brokers." />}>
            {(data) => (
              <>
                <DataStamp items={[
                  { label: 'Connection', value: <span data-testid="connection">{data.connection}</span> },
                  { label: 'Brokers', value: String(data.brokers.length) },
                  { label: 'Source', value: <>GET /v1/brokers <SyntheticTag /></> },
                ]} />
                <BrokerCards data={data} />
              </>
            )}
          </Async>
        </Panel>
        <Panel title="Reconciliation health" note="Paper OMS against the simulated brokers' records, for the accounts of this identity.">
          <Async state={brokers} label="reconciliation health">
            {(data) => (
              <Kv rows={[
                ['Orders in UNKNOWN state', <><span data-testid="unknown-orders">{String(data.reconciliation.unknown_orders)}</span> <StatusBadge status={data.reconciliation.unknown_orders === 0 ? 'OK' : 'ACTION REQUIRED'} tone={data.reconciliation.unknown_orders === 0 ? 'good' : 'bad'} /></>],
                ['Reconciliation discrepancies', <>{String(data.reconciliation.discrepancies)} <StatusBadge status={data.reconciliation.discrepancies === 0 ? 'OK' : 'DISCREPANCY'} tone={data.reconciliation.discrepancies === 0 ? 'good' : 'bad'} /></>],
                ['Unreconciled orders', data.reconciliation.unreconciled_order_ids.length === 0 ? 'none' : (
                  <ul className="tight">
                    {data.reconciliation.unreconciled_order_ids.map((id) => <li key={id}><Link to={`/trading?order=${encodeURIComponent(id)}`}>{id}</Link></li>)}
                  </ul>
                )],
              ]} />
            )}
          </Async>
        </Panel>
        <Panel title="Capability registry" wide note="Status of each of the thirty integrated projects.">
          <Async state={capabilities} label="capability registry" isEmpty={(d) => d.projects.length === 0} empty={<EmptyState title="The registry is empty." />}>
            {(data) => {
              const rows = data.projects.filter((p) => status === 'ALL' || p.status === status);
              const counts = data.status_vocabulary.map((s) => `${s}: ${data.projects.filter((p) => p.status === s).length}`).join(' · ');
              return (
                <>
                  <DataStamp items={[
                    { label: 'Mode', value: <StatusBadge status={data.mode} tone="info" /> },
                    { label: 'Supported modes', value: data.supported_modes.join(', ') },
                    { label: 'Projects', value: <span data-testid="project-count">{String(data.projects.length)}</span> },
                    { label: 'By status', value: counts },
                  ]} />
                  <p className="muted">{data.note}.</p>
                  <div className="toolbar">
                    <label className="field-inline">Status
                      <select value={status} onChange={(e) => setStatus(e.target.value)}>
                        <option value="ALL">All</option>
                        {data.status_vocabulary.map((s) => <option key={s} value={s}>{s}</option>)}
                      </select>
                    </label>
                    <span className="muted" role="status">{rows.length} of {data.projects.length} shown</span>
                  </div>
                  {rows.length === 0 ? <EmptyState title={`No project has status ${status}.`} /> : (
                    <Table<CapabilityProject>
                      caption="Capability registry"
                      hideCaption
                      dense
                      rows={rows}
                      rowKey={(p) => String(p.project_number)}
                      columns={[
                        { key: 'n', header: '#', numeric: true, cell: (p) => String(p.project_number) },
                        { key: 'cap', header: 'Capability', rowHeader: true, cell: (p) => <><strong>{p.capability}</strong><br /><span className="muted">{p.project_dir}</span></> },
                        { key: 'resp', wrap: true, header: 'Responsibility', cell: (p) => p.responsibility },
                        { key: 'status', header: 'Status', cell: (p) => <StatusBadge status={p.status} /> },
                        { key: 'tr', header: 'Transport', cell: (p) => `${p.language} / ${p.transport}` },
                        { key: 'ver', wrap: true, header: 'Last verification', cell: (p) => (p.last_verification ? <><StatusBadge status={p.last_verification.status} /> {p.last_verification.verified_at ? formatLondon(p.last_verification.verified_at) : ''}</> : <span className="muted">no integration report on disk</span>) },
                        { key: 'detail', wrap: true, header: 'Operations and limitations', cell: (p) => <ProjectDetail project={p} /> },
                      ]}
                    />
                  )}
                </>
              );
            }}
          </Async>
        </Panel>
      </div>
    </>
  );
}
