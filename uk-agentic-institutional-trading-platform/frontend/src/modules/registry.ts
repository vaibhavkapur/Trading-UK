export interface ModuleDef {
  path: string;
  label: string;
  /** shown in the nav for orientation; also the document title */
  short: string;
}

/** The fourteen modules, in navigation order, plus the audit view. */
export const MODULES: ModuleDef[] = [
  { path: '/market', label: 'Market Overview', short: '01' },
  { path: '/trading', label: 'Trading Terminal', short: '02' },
  { path: '/copilot', label: 'AI Copilot', short: '03' },
  { path: '/strategy-lab', label: 'Strategy Lab', short: '04' },
  { path: '/portfolio', label: 'Portfolio Manager', short: '05' },
  { path: '/options', label: 'Options Analytics', short: '06' },
  { path: '/fixed-income', label: 'Fixed Income Desk', short: '07' },
  { path: '/fx', label: 'FX Trading Desk', short: '08' },
  { path: '/commodities', label: 'Commodities Desk', short: '09' },
  { path: '/execution', label: 'Execution Analytics', short: '10' },
  { path: '/risk', label: 'Risk Dashboard', short: '11' },
  { path: '/compliance', label: 'Compliance Centre', short: '12' },
  { path: '/surveillance', label: 'Market Surveillance', short: '13' },
  { path: '/brokers', label: 'Broker Management', short: '14' },
];

export const AUDIT_MODULE: ModuleDef = { path: '/audit', label: 'Audit Trail', short: 'AU' };

export const SIMULATION_LABEL = 'OFFLINE SIMULATION — synthetic data';
export const SIMULATION_DETAIL = 'No real orders, brokers or money. There is no live mode.';
