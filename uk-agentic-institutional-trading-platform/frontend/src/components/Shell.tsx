import { useEffect, useRef } from 'react';
import type { ReactNode } from 'react';
import { Link, NavLink, useLocation } from 'react-router-dom';
import { canSignIn, useSession } from '../auth/SessionContext';
import { formatLondon } from '../lib/format';
import { useSystem } from '../lib/SystemContext';
import { AUDIT_MODULE, MODULES, SIMULATION_DETAIL, SIMULATION_LABEL } from '../modules/registry';
import { StatusBadge } from './ui';

export function SimulationFlag() {
  return (
    <p className="sim-flag" data-testid="simulation-flag">
      <strong>{SIMULATION_LABEL}</strong>
      <span className="sim-flag-detail"> · {SIMULATION_DETAIL}</span>
    </p>
  );
}

function IdentitySwitcher() {
  const { session, identities, signIn, signOut, signingIn, signInError } = useSession();
  if (!session) return null;
  return (
    <div className="identity">
      <div className="identity-who">
        <span className="identity-name" data-testid="identity-name">{session.display_name}</span>
        <span className="identity-role">
          role <code>{session.role}</code> · {session.accounts.join(', ') || 'no account'}
        </span>
      </div>
      <label className="field-inline">
        <span className="sr-only">Switch demo identity</span>
        <select
          title="Dev-only sign-in: switch to another fictional demo identity"
          value={session.user_id}
          disabled={signingIn}
          onChange={(event) => { void signIn(event.target.value); }}
        >
          {identities.length === 0 ? <option value={session.user_id}>{session.user_id}</option> : null}
          {identities.map((identity) => (
            <option key={identity.user_id} value={identity.user_id} disabled={!canSignIn(identity)}>
              {identity.user_id} — {identity.role}{canSignIn(identity) ? '' : ' (no API read permission)'}
            </option>
          ))}
        </select>
      </label>
      <button type="button" className="btn btn-quiet" onClick={signOut}>Sign out</button>
      {signInError ? <span className="identity-error" role="alert">Switch failed: {signInError.message}</span> : null}
    </div>
  );
}

function SystemStatus() {
  const { health, healthError, healthLoading } = useSystem();
  if (healthError && !health) {
    return (
      <div className="sys" role="status">
        <span className="sys-item"><span className="sys-label">Backend</span> <StatusBadge status="UNREACHABLE" tone="bad" title={healthError.message} /></span>
      </div>
    );
  }
  if (!health) {
    return <div className="sys" role="status"><span className="sys-item muted">{healthLoading ? 'Checking backend…' : 'Backend status unknown'}</span></div>;
  }
  const kill = health.kill_switch;
  return (
    <div className="sys">
      <span className="sys-item" title="The scenario clock is simulated time from the API. It is not wall-clock time.">
        <span className="sys-label">Scenario clock</span>{' '}
        <time dateTime={health.scenario_clock} className="num" data-testid="scenario-clock">{formatLondon(health.scenario_clock)}</time>
      </span>
      <span className="sys-item">
        <span className="sys-label">Kill switch</span>{' '}
        <Link to="/compliance#kill-switch" className="sys-link" data-testid="kill-switch-status">
          <StatusBadge status={kill.active ? 'ACTIVE — submissions blocked' : 'INACTIVE'} tone={kill.active ? 'bad' : 'good'} title={`${kill.reason} (v${kill.version}, ${kill.updated_by})`} />
        </Link>
      </span>
      <span className="sys-item">
        <span className="sys-label">Backend</span>{' '}
        <StatusBadge status={healthError ? 'UNREACHABLE' : health.status} tone={healthError ? 'bad' : health.status === 'ok' ? 'good' : 'warn'} title={`mode ${health.mode}, database ${health.database}, API v${health.version}`} />
        <span className="muted"> v{health.version}</span>
      </span>
    </div>
  );
}

export function Shell({ children }: { children: ReactNode }) {
  const location = useLocation();
  const mainRef = useRef<HTMLElement>(null);
  const { health } = useSystem();
  const current = [...MODULES, AUDIT_MODULE].find((m) => location.pathname === m.path || location.pathname.startsWith(`${m.path}/`));

  useEffect(() => {
    document.title = `${current ? current.label : 'Terminal'} — UK Trading Terminal (OFFLINE SIMULATION)`;
  }, [current]);

  return (
    <div className="shell">
      <a className="skip-link" href="#main" onClick={() => mainRef.current?.focus()}>Skip to main content</a>
      <header className="topbar">
        <div className="topbar-brand">
          <span className="brand">UK Trading Terminal</span>
          <SimulationFlag />
        </div>
        <SystemStatus />
        <IdentitySwitcher />
      </header>
      <nav className="sidenav" aria-label="Modules">
        <ul>
          {MODULES.map((module) => (
            <li key={module.path}>
              <NavLink to={module.path} className={({ isActive }) => `nav-link${isActive ? ' nav-link-active' : ''}`}>
                <span className="nav-index" aria-hidden="true">{module.short}</span>
                {module.label}
              </NavLink>
            </li>
          ))}
        </ul>
        <ul className="sidenav-extra">
          <li>
            <NavLink to={AUDIT_MODULE.path} className={({ isActive }) => `nav-link${isActive ? ' nav-link-active' : ''}`}>
              <span className="nav-index" aria-hidden="true">{AUDIT_MODULE.short}</span>
              {AUDIT_MODULE.label}
            </NavLink>
          </li>
        </ul>
        <p className="sidenav-note">Paper trading only. Every figure is synthetic.</p>
      </nav>
      <main id="main" className="main" tabIndex={-1} ref={mainRef}>
        {children}
      </main>
      <footer className="footer">
        <span>{health?.notice ?? 'OFFLINE SIMULATION - synthetic data - no real orders, brokers or money'}</span>
        <span className="muted"> · mode {health?.mode ?? 'OFFLINE_SIMULATION'} · not investment advice</span>
      </footer>
    </div>
  );
}
