/**
 * Wire types for the v1 API (see backend/src/uk_trading/api/app.py).
 * Decimal amounts are strings on the wire and stay strings here.
 */

export type Json = string | number | boolean | null | Json[] | { [key: string]: Json };
export type JsonObject = { [key: string]: Json };
export type Decimal = string;

export interface Page<T> {
  items: T[];
  total: number;
  limit: number;
  offset: number;
}

// -- session ------------------------------------------------------------------

export interface Identity {
  user_id: string;
  display_name: string;
  role: string;
  accounts: string[];
  permissions: string[];
}

export interface Session extends Identity {
  token: string;
  dev_only?: boolean;
}

export interface IdentitiesResponse {
  dev_only: boolean;
  identities: Identity[];
}

export interface KillSwitchState {
  active: boolean;
  reason: string;
  version: number;
  updated_by: string;
  updated_at: string;
}

export interface ReservationBucket {
  bucket: string;
  cap: Decimal;
  reserved: Decimal;
  used: Decimal;
  policy_version: string;
}

export interface ReservationSummary {
  buckets: ReservationBucket[];
  held_reservations: number;
  held_amount: Decimal;
}

export interface Health {
  status: string;
  mode: string;
  scenario_clock: string;
  database: string;
  schema_versions: string[];
  policy_version: string;
  kill_switch: KillSwitchState;
  outbox_queue_depth: number;
  outbox_oldest_pending: string | null;
  orders: Record<string, number>;
  unknown_orders: number;
  reservations: ReservationSummary;
  rejected_proposals: number;
  reconciliation_discrepancies: number;
  market_snapshot: { snapshot_id: string; max_quote_age_seconds: number };
  egress_guard: { installed: boolean; denied_attempts: number };
  version: string;
  notice: string;
}

// -- market -------------------------------------------------------------------

export interface Provenance {
  source_id: string;
  synthetic: boolean;
  dataset_hash: string | null;
  note: string;
}

export interface Quote {
  instrument_id: string;
  bid: Decimal | null;
  ask: Decimal | null;
  last: Decimal | null;
  quote_unit: string;
  source_time: string;
  received_time: string;
  as_of: string;
  quality: string;
  source_id: string;
  executable: boolean;
  symbol: string;
  name: string;
  asset_class: string;
  settlement_currency: string;
  age_seconds: number;
  fresh: boolean;
  mid: Decimal | null;
}

export interface FxRate {
  base: string;
  quote: string;
  bid: Decimal;
  ask: Decimal;
  mid: Decimal;
  timestamp: string;
  source_id: string;
  triangulation_path: string[];
}

export interface MarketSnapshot {
  snapshot_id: string;
  snapshot_hash: string;
  as_of: string;
  as_of_london: string;
  scenario_clock: string;
  scenario_clock_london: string;
  max_quote_age_seconds: number;
  provenance: Provenance;
  quotes: Quote[];
  fx_rates: FxRate[];
  synthetic: boolean;
}

export interface Instrument {
  instrument_id: string;
  symbol: string;
  name: string;
  asset_class: string;
  venue_ids: Record<string, string>;
  quote_unit: string;
  settlement_currency: string;
  tick_size: Decimal;
  lot_size: Decimal;
  multiplier: Decimal;
  expiry: string | null;
  calendar: string;
  provenance: Provenance;
}

// -- portfolio ----------------------------------------------------------------

export interface Position {
  instrument_id: string;
  asset_class: string;
  quantity: Decimal;
  average_cost: Decimal;
  cost_basis: Decimal;
  settlement_currency: string;
  market_price: Decimal | null;
  quote_unit: string;
  market_value_native: Decimal | null;
  market_value_base: Decimal | null;
  unrealised_pnl_base: Decimal | null;
  exposure_base: Decimal | null;
  valuation_status: string;
  symbol: string;
  name: string;
  weight_pct: Decimal | null;
}

export interface CashBalance {
  currency: string;
  amount: Decimal;
  reserved: Decimal;
  amount_base: Decimal;
}

export interface PortfolioSnapshot {
  snapshot_id: string;
  portfolio_id: string;
  account_id: string;
  as_of: string;
  base_currency: string;
  positions: Position[];
  cash: CashBalance[];
  pending_exposure_base: Decimal;
  nav_base: Decimal;
  realised_pnl_base: Decimal;
  fees_base: Decimal;
  valuation_policy: string;
  market_snapshot_id: string;
  fx_refs: string[];
  complete: boolean;
  missing_inputs: string[];
  journal_entries: number;
}

export interface PortfolioOverlayItem {
  instrument_id: string;
  nominal?: Decimal;
  quantity?: Decimal;
  purpose: string;
}

export interface PortfolioView {
  portfolio_id: string;
  account_id: string;
  description: string;
  snapshot: PortfolioSnapshot;
  as_of_london: string;
  reconciliation: { trial_balance: Record<string, Decimal>; balanced: boolean; journal_entries: number };
  overlays: { gilt_ladder: PortfolioOverlayItem[]; derivatives: PortfolioOverlayItem[]; note: string | null };
  synthetic: boolean;
}

export interface PortfolioListItem {
  portfolio_id: string;
  account_id: string;
  base_currency: string;
  description: string;
}

// -- proposals, policy, approvals ----------------------------------------------

export interface OrderLeg {
  leg_id: string;
  instrument_id: string;
  side: 'BUY' | 'SELL';
  quantity: Decimal;
  order_type: string;
  limit_price: Decimal | null;
  quote_unit: string;
  settlement_currency: string;
}

export interface RoutingEnvelope {
  eligible_venues: string[];
  eligible_brokers?: string[];
  max_quantity: Decimal;
  max_notional_base: Decimal;
  max_cost_base: Decimal;
  limit_price_bound: Decimal | null;
  expires_at: string;
}

export interface OrderProposal {
  proposal_id: string;
  version: number;
  account_id: string;
  portfolio_id: string;
  proposer_id: string;
  created_at: string;
  expires_at: string;
  snapshot_id: string;
  snapshot_hash: string;
  legs: OrderLeg[];
  evidence_ids: string[];
  estimated_notional_base: Decimal;
  estimated_costs_base: Decimal;
  policy_version: string;
  routing_envelope: RoutingEnvelope;
  rationale: string;
  assumptions: string[];
  correlation_id: string;
  mode: string;
}

export interface PolicyFinding {
  rule_id: string;
  passed: boolean;
  reason_code: string;
  message: string;
  observed: string | null;
  limit: string | null;
}

export interface PolicyDecision {
  decision_id: string;
  proposal_id: string;
  proposal_hash: string;
  policy_version: string;
  result: string;
  stage: string;
  reason_codes: string[];
  findings: PolicyFinding[];
  decided_at: string;
  expires_at: string;
  reviewer_requirements: string[];
  reservation_ids: string[];
  input_versions: Record<string, string>;
}

export interface Approval {
  approval_id: string;
  proposal_id: string;
  proposal_hash: string;
  approver_id: string;
  approver_role: string;
  decision: 'APPROVE' | 'REJECT';
  nonce: string;
  decided_at: string;
  expires_at: string;
  note: string | null;
  consumed_at?: string | null;
}

export interface Order {
  order_id: string;
  client_order_id: string;
  proposal_id: string;
  leg_id: string;
  parent_order_id: string | null;
  account_id: string;
  portfolio_id: string;
  broker_id: string;
  venue_id: string;
  instrument_id: string;
  side: 'BUY' | 'SELL';
  quantity: Decimal;
  order_type: string;
  limit_price: Decimal | null;
  quote_unit: string;
  settlement_currency: string;
  status: string;
  filled_quantity: Decimal;
  version: number;
  reconciled: boolean;
  created_at: string;
  correlation_id: string;
}

export interface OrderListItem extends Order {
  remaining_quantity: Decimal;
  symbol: string;
  fills: number;
}

export interface RouteCandidateEstimate {
  venue_id: string;
  eligible: boolean;
  reason: string | null;
  fees_base: Decimal | null;
  avg_net_price_quote_unit: Decimal | null;
}

export interface CostEstimate {
  broker_fees: Decimal;
  venue_fees?: Decimal;
  notes: string[];
  legs: Array<{
    leg_id?: string;
    broker_fees: Decimal;
    venue_fees?: Decimal;
    broker_id: string;
    venue_id: string;
    notes: string[];
    route_candidates: RouteCandidateEstimate[];
    baseline?: RouteBaseline;
  }>;
}

export interface ProposalView {
  proposal: OrderProposal;
  proposal_hash: string;
  status: string;
  workflow_id: string | null;
  policy_decisions: PolicyDecision[];
  approval: Approval | null;
  orders: Order[];
  cost_estimate?: CostEstimate;
  replayed?: boolean;
}

export interface ProposalListItem {
  proposal_id: string;
  proposal_hash: string;
  status: string;
  account_id: string;
  portfolio_id: string;
  proposer_id: string;
  workflow_id: string | null;
  created_at: string;
  expires_at: string;
  legs: OrderLeg[];
  estimated_notional_base: Decimal;
  estimated_costs_base: Decimal;
}

export interface ApprovalResult {
  approval: Approval;
  execution: {
    command_id: string;
    proposal_id: string;
    approval_id: string;
    decision_id: string;
    order_ids: string[];
    status: string;
    replayed: boolean;
  } | null;
  workflow_id: string | null;
  proposal: ProposalView;
}

// -- orders ---------------------------------------------------------------------

export interface ExecutionReport {
  exec_id: string;
  order_id: string;
  client_order_id: string;
  broker_id: string;
  venue_id: string;
  sequence: number;
  exec_type: string;
  last_quantity: Decimal;
  last_price: Decimal | null;
  cumulative_quantity: Decimal;
  leaves_quantity: Decimal;
  quote_unit: string;
  fee_amount: Decimal;
  fee_currency: string;
  settlement_currency: string;
  executed_at: string;
  reject_reason: string | null;
  source: string;
}

export interface Fill {
  fill_id: string;
  exec_id: string;
  order_id: string;
  instrument_id: string;
  side: 'BUY' | 'SELL';
  quantity: Decimal;
  price: Decimal;
  quote_unit: string;
  gross_amount: Decimal;
  fee_amount: Decimal;
  fee_currency: string;
  settlement_currency: string;
  executed_at: string;
  venue_id: string;
  broker_id: string;
}

export interface OrderReservation {
  bucket: string;
  status: string;
  amount: Decimal;
  consumed: Decimal;
}

export interface RouteStrategyResult {
  router_state?: string;
  fill_quantity?: Decimal;
  fully_filled?: boolean;
  child_orders?: number;
  gross_notional_base?: Decimal;
  fees_base?: Decimal;
  net_notional_base?: Decimal;
  avg_net_price_base?: Decimal;
  avg_net_price_quote_unit?: Decimal;
  arrival_mid_base?: Decimal;
  implementation_shortfall_bps?: Decimal;
}

export interface RouteCandidate extends RouteStrategyResult {
  venue_id: string;
  in_envelope: boolean;
  known_to_router: boolean;
  eligible: boolean;
  reason: string | null;
  reason_detail: string | null;
  fee_schedule?: {
    taker_hundredths_bps: number;
    maker_hundredths_bps: number;
    clearing_hundredths_bps: number;
    fixed_ticket_fee: Decimal;
    fee_ccy: string;
  };
  one_way_latency_us?: number;
}

export interface RouteBaseline {
  primary_venue: string;
  strategies: Record<string, RouteStrategyResult>;
  smart_saving_vs_single_primary_base: Decimal;
}

export interface RoutePlan {
  order_ref: string;
  instrument_id: string;
  router_instrument_id?: string;
  router_asset_class?: string;
  side: string;
  quantity: Decimal;
  limit_price_quote_unit: Decimal | null;
  quote_unit: string;
  base_currency: string;
  time_in_force: string;
  candidates: RouteCandidate[];
  eligible_venues: string[];
  chosen_venue: string | null;
  selection_basis: string;
  chosen: RouteStrategyResult | null;
  best_single_venue: string | null;
  split_recommended: boolean;
  allocations: Array<{ venue_id: string; quantity: Decimal; child_orders: number; gross_notional_base: Decimal; fees_base: Decimal }>;
  smart_route?: RouteStrategyResult | null;
  baseline: RouteBaseline | null;
  envelope: RoutingEnvelope;
  inputs: JsonObject;
  router: JsonObject;
  limitations: string[];
}

export interface OrderDetail {
  order: Order;
  remaining_quantity: Decimal;
  execution_reports: ExecutionReport[];
  fills: Fill[];
  reservations: OrderReservation[];
  route_plan: RoutePlan | null;
  tca_report_id: string | null;
  reconciliation: { reconciled: boolean; requires_action: boolean };
}

export interface RouteComparison {
  instrument_id: string;
  side: string;
  quantity: Decimal;
  limit_price: Decimal | null;
  quote_unit: string;
  notional_gbp: Decimal;
  eligible_brokers: string[];
  plan: RoutePlan;
  synthetic: boolean;
}

export interface TcaReport {
  report_id: string;
  parent_order_id: string;
  child_order_ids: string[];
  side: string;
  ordered_quantity: Decimal;
  filled_quantity: Decimal;
  arrival_price: Decimal;
  arrival_time: string;
  average_fill_price: Decimal | null;
  quote_unit: string;
  implementation_shortfall_bps: Decimal | null;
  shortfall_amount: Decimal | null;
  fee_amount: Decimal;
  fee_currency: string;
  fx_rate_to_base: Decimal;
  total_cost_base: Decimal | null;
  sign_convention: string;
  limitations: string[];
  attribution: JsonObject;
}

// -- risk and controls ------------------------------------------------------------

export interface ExposureGroup {
  group: string;
  long_base: Decimal;
  short_base: Decimal;
  gross_base: Decimal;
  net_base: Decimal;
  gross_pct_nav: number;
  net_pct_nav: number;
}

export interface VarMetric {
  method: string;
  confidence: number;
  horizon_days: number;
  var_base: Decimal;
  es_base: Decimal;
  var_pct_nav: number;
  es_pct_nav: number;
  sample_size: number;
}

export interface SiblingLimit {
  limit_id: string;
  metric: string;
  observed: number | null;
  soft: number | null;
  hard: number | null;
  severity: string;
}

export interface StressScenario {
  scenario_id: string;
  name: string;
  category: string;
  description: string;
  factor_shocks: Record<string, number>;
  fx_shocks: Record<string, number>;
  pnl_base: Decimal;
  pnl_pct_nav: number;
  liquidity_cost_base: Decimal;
  total_stressed_pnl_base: Decimal;
  total_stressed_pnl_pct_nav: number;
  by_asset_class_pnl_base: Record<string, Decimal>;
  top_losers: Array<[string, Decimal]>;
  top_gainers: Array<[string, Decimal]>;
  complete: boolean;
  uncovered: string[];
}

export interface SingleNameConcentration {
  instrument_id: string;
  asset_class: string;
  market_value_base: Decimal;
  pct_nav: number;
  abs_pct_nav: number;
  pct_gross: number;
}

export interface RiskReport {
  report_id: string;
  portfolio_snapshot_id: string;
  model: string;
  model_version: string;
  horizon_days: number;
  confidence: number;
  exposures: {
    nav_base: Decimal;
    snapshot_nav_base: Decimal;
    nav_tie_out_difference: Decimal;
    cash_base: Decimal;
    positions_market_value_base: Decimal;
    long_base: Decimal;
    short_base: Decimal;
    gross_base: Decimal;
    net_base: Decimal;
    gross_leverage: number;
    net_leverage: number;
    non_base_net_exposure_base: Decimal;
    non_base_net_pct_nav: number;
    by_asset_class: ExposureGroup[];
    by_currency: ExposureGroup[];
    factor_exposures_base: Record<string, number>;
    dv01_base: Record<string, Json>;
    var: {
      method: string;
      weighting: string;
      quantile: string;
      window: [string, string];
      observations: number;
      horizon_days: number;
      horizon_scaling: string;
      confidence: number;
      sign: string;
      metrics: VarMetric[];
      component_var_99_base: Record<string, number>;
      portfolio_daily_vol: number;
      nonlinear_instruments: string[];
      backtest: JsonObject;
      covered_subset_var_base: Decimal;
    };
    coverage: { covered_gross_pct: number; uncovered: Json[] };
    sibling_fixtures: { clock: string; return_window: [string, string]; return_observations: number; hashes: Record<string, string> };
    sibling_limits: SiblingLimit[];
    [key: string]: Json | unknown;
  };
  var_base: Decimal;
  scenarios: StressScenario[];
  concentration: {
    single_name: SingleNameConcentration[];
    max_single_name_pct_nav: number;
    hhi_gross: number;
    top_5_gross_pct: number;
    by_sector: ExposureGroup[];
    by_currency: ExposureGroup[];
    by_region: ExposureGroup[];
  };
  assumptions: string[];
  missing_inputs: string[];
  complete: boolean;
  created_at: string;
}

export interface RiskResponse {
  report: RiskReport;
  limits: {
    policy_version: string;
    portfolio_limits: Record<string, Json>;
    pretrade: Record<string, Json>;
    reservations: ReservationSummary;
    note: string;
  };
  synthetic: boolean;
}

export interface ControlsResponse {
  kill_switch: KillSwitchState;
  policy_version: string;
  policy: JsonObject;
  policy_history: Array<{ policy_version: string; activated_at: string; activated_by: string; active: number }>;
  reservations: ReservationSummary;
  kill_switch_semantics: Record<string, string>;
  note: string;
}

// -- research and desks ------------------------------------------------------------

export interface ResearchKind {
  kind: string;
  project: number;
  capability: string;
  description: string;
  parameters: { properties?: Record<string, JsonObject>; [key: string]: Json | undefined };
}

export interface ResearchRun {
  run_id: string;
  kind: string;
  project: number;
  capability: string;
  parameters: JsonObject;
  result: JsonObject;
  result_hash: string;
}

export interface ResearchRunError {
  error: ApiErrorShape;
}

export interface ApiErrorShape {
  code: string;
  message: string;
  details?: JsonObject;
}

export interface ResearchJob {
  job_id: string;
  kind: string;
  parameters: JsonObject;
  requested_by: string;
  status: string;
  error: ApiErrorShape | string | null;
  run_id: string | null;
  result_hash: string | null;
  run?: ResearchRun | null;
}

export interface DeskResponse {
  desk: string;
  runs: Record<string, ResearchRun | ResearchRunError>;
  synthetic: boolean;
  fx_rates?: FxRate[];
  currency_exposure?: Record<string, { cash_native: Decimal; cash_base: Decimal; positions_base: Decimal }>;
  nav_base?: Decimal;
  base_currency?: string;
  convention?: string;
}

// -- workflows -----------------------------------------------------------------------

export interface AgentOutput {
  role: string;
  observed: string[];
  assumptions: string[];
  interpretations: string[];
  missing_inputs: string[];
  evidence_ids: string[];
  abstained: boolean;
  abstain_reason: string | null;
  [key: string]: Json;
}

export interface WorkflowTrailStep {
  actor: string;
  at: string;
  from: string;
  to: string;
  reason: string;
  reference_workflow?: string;
}

export interface WorkflowAgentRun {
  provider: string;
  roles: string[];
  outputs: string[];
  evidence_ids: string[];
  excluded_evidence: Json[];
  model_fallbacks: Json[];
  abstentions: Record<string, Json>;
  run_hash: string;
  tool_calls: number;
  tool_calls_denied: number;
  tool_errors: Json[];
}

export interface Workflow {
  workflow_id: string;
  account_id: string;
  portfolio_id: string;
  state: string;
  request: string;
  scenario_id: string;
  created_by: string;
  created_at: string;
  updated_at: string;
  correlation_id: string;
  mode: string;
  version: number;
  agent: WorkflowAgentRun | null;
  outputs: Record<string, AgentOutput>;
  proposal: ProposalView | null;
  proposal_id: string | null;
  approval_id: string | null;
  command_id: string | null;
  decision_ids: string[];
  order_ids: string[];
  post_trade: {
    notes: string[];
    portfolio_snapshot_id: string | null;
    risk_report_id: string | null;
    surveillance_case_ids: string[];
    tca_report_ids: string[];
  } | null;
  summary: { headline: string; next_human_action: string } | null;
  trail: WorkflowTrailStep[];
  cost_estimate?: CostEstimate | null;
}

export interface WorkflowListItem {
  workflow_id: string;
  account_id: string;
  portfolio_id: string;
  state: string;
  created_by: string;
  created_at: string;
  updated_at: string;
  request: string;
  proposal_id: string | null;
  summary: { headline: string; next_human_action: string } | null;
  scenario_id: string;
}

// -- audit, surveillance, brokers ------------------------------------------------------

export interface AuditEvent {
  sequence: number;
  event_id: string;
  correlation_id: string;
  causation_id: string | null;
  actor: string;
  actor_role: string;
  action: string;
  object_type: string;
  object_id: string;
  object_version: number | null;
  outcome: string;
  timestamp: string;
  payload_hash: string;
  payload: JsonObject;
  prev_hash: string;
  integrity_hash: string;
}

export interface AuditEventsResponse {
  items: AuditEvent[];
  next_after: number;
  limit: number;
  scope: string;
}

export interface AuditChain {
  valid: boolean;
  records: number;
  head_hash: string | null;
  [key: string]: Json;
}

export interface AuditVerifyResponse {
  chain: AuditChain;
  checkpoint: { sequence: number; head_hash: string | null } | null;
  limits: string;
}

export interface EvidenceItem {
  evidence_id: string;
  kind: string;
  claims: string[];
  limitations: string[];
  effective_time: string | null;
  availability_time: string | null;
  retrieval_time: string | null;
  checksum: string;
  payload?: Json;
  [key: string]: Json | undefined;
}

export interface EvidencePackage {
  workflow: Workflow;
  agent_outputs: Record<string, AgentOutput>;
  evidence: EvidenceItem[];
  proposal: ProposalView | null;
  orders: OrderDetail[];
  post_trade: JsonObject;
  events: Array<{ event_id: string; event_type: string; aggregate_id: string; aggregate_version: number; occurred_at: string; recorded_at: string; correlation_id: string; mode: string; payload: JsonObject }>;
  audit_timeline: AuditEvent[];
  audit_chain: AuditChain;
  mode: string;
  disclaimer: string;
  package_hash: string;
}

export interface SurveillanceCase {
  case_id: string;
  status?: string;
  [key: string]: Json | undefined;
}

export interface BrokerCapabilities {
  broker_id: string;
  account_alias: string;
  mode: string;
  asset_classes: string[];
  venues: string[];
  order_types: string[];
  supports_partial_fills: boolean;
  supports_streaming: boolean;
  constraints: Record<string, string>;
  unsupported: string[];
  verification_status: string;
}

export interface BrokersResponse {
  brokers: BrokerCapabilities[];
  connection: string;
  reconciliation: { unknown_orders: number; unreconciled_order_ids: string[]; discrepancies: number };
}

export interface CapabilityProject {
  project_number: number;
  project_dir: string;
  capability: string;
  responsibility: string;
  language: string;
  transport: string;
  supported_modes: string[];
  status: string;
  operations: string[];
  limitations: string[];
  last_verification: { status: string; output_sha256: string | null; verified_at: string | null; invoked: string[] } | null;
}

export interface CapabilitiesResponse {
  mode: string;
  supported_modes: string[];
  projects: CapabilityProject[];
  status_vocabulary: string[];
  note: string;
}
