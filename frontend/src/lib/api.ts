/** Typed client for the Forsyn backend. All requests go through the same-origin /api proxy. */

export type AssetClass = "equity" | "etf" | "metal" | "forex" | "crypto" | "index";

export interface Venue {
  id: number;
  code: string;
  name: string;
  country: string | null;
  timezone: string;
}

export interface Instrument {
  id: number;
  venue: Venue;
  external_id: string;
  symbol: string;
  name: string;
  name_fa: string | null;
  asset_class: AssetClass;
  instrument_type: string;
  base_currency: string | null;
  quote_currency: string;
  isin?: string | null;
  exchange?: string | null;
  is_active: boolean;
  updated_at: string;
}

export interface Page<T> {
  items: T[];
  total: number;
  limit: number;
  offset: number;
}

export interface Health {
  status: "ok" | "degraded";
  version: string;
  time: string;
  components: Record<string, { ok: boolean; detail: string | null }>;
}

export type Timeframe = "1h" | "4h" | "1d";

export interface MarketVenue {
  code: string;
  name: string;
  note: string;
  enabled: boolean;
  instruments: number;
}

export interface VenueCheck {
  code: string;
  ok: boolean;
  latency_ms: number;
  error_kind: string | null;
  error: string | null;
}

export interface SyncResult {
  venue: string;
  total: number;
  created: number;
  updated: number;
  deactivated: number;
  calendar_days: number | null;
}

export interface Capabilities {
  timeframes: Timeframe[];
  calendar: string | null;
  adjustable: boolean;
  adjustment: "inferred" | "dividends" | null;
  disclosures: boolean;
  price_unit: string;
  exchange: string | null;
  notes: string[];
}

export interface FetchReport {
  status: "ok" | "partial" | "error";
  source: string;
  received: number;
  stored: number;
  incomplete_dropped: number;
  invalid: string[];
  duplicates: number;
  no_trade: number;
  corporate_actions: number;
  error_kind: string | null;
  error: string | null;
}

export interface BarPoint {
  t: number;
  o: number;
  h: number;
  l: number;
  c: number;
  v: number | null;
  /** Exchange official close where it differs from the last trade `c` (TSETMC). */
  oc?: number | null;
  turnover?: number | null;
  trades?: number | null;
}

export interface Adjustment {
  date: string;
  factor: number;
  prev_close: number;
  ref_price: number;
  explained_by: string[];
  missing_sessions: number;
  applied: boolean;
  status: "explained" | "unexplained" | "data_gap";
}

export interface Disclosure {
  tracing_no: number;
  symbol: string;
  company_name: string;
  title: string;
  letter_code: string | null;
  published_at: string;
  published_at_jalali: string;
  url: string | null;
  excel_url: string | null;
  retrieved_at: string;
}

export interface BarSeries {
  instrument_id: number;
  timeframe: Timeframe;
  sources: string[];
  bars: BarPoint[];
  last_bar_open: string | null;
  last_retrieved_at: string | null;
  freshness: "fresh" | "stale" | "missing" | "unknown";
  bars_behind: number;
  gaps: { after: string; missing: number }[];
  gap_basis: "continuous" | "calendar" | "none";
  adjusted: boolean;
  adjustments: Adjustment[];
  last_fetch: {
    status: string;
    finished_at: string | null;
    error: string | null;
    received?: number;
    invalid_rejected?: number;
  } | null;
  note: string;
  notes: string[];
}

export interface Point {
  t: number;
  v: number;
}

export interface StateOut {
  label: string;
  strength: string | null;
  evidence: string[];
}

export interface DataQualityIssue {
  code: string;
  severity: "info" | "degrade" | "insufficient" | "invalid";
  message: string;
  count: number;
  examples: string[];
}

export interface DataQuality {
  state: "valid" | "degraded" | "insufficient" | "invalid";
  bars: number;
  issues: DataQualityIssue[];
}

export interface Zone {
  low: number;
  high: number;
  mid: number;
  side: "support" | "resistance" | "inside";
  distance_atr: number;
  distance_pct: number;
  sources: string[];
  families: string[];
  independent_families: number;
  dynamic: boolean;
  invalidation: string;
  touches: number;
  last_touch: string | null;
  reaction_atr_mean: number | null;
  reactions_measured: number;
  breaks_up: number;
  breaks_down: number;
  retests_held: number;
  retests_failed: number;
}

export interface SwingOut {
  ts: string;
  kind: "high" | "low";
  price: number;
  status: "confirmed" | "provisional";
  confirmed_at: string | null;
  label: string | null;
}

export interface StructureOut {
  pivot_k: number;
  state: string;
  bias_from_breaks: "bullish" | "bearish" | null;
  swings: SwingOut[];
  provisional: SwingOut[];
  breaks: { ts: string; event: "BOS" | "CHOCH"; direction: "up" | "down"; level: number }[];
  rule: string;
}

export interface RegimeOut {
  trend: string;
  volatility: string;
  serial_dependence: string;
  volatility_clustering: boolean | null;
  noise: boolean;
  liquidity: string;
  transition: { from: string; to: string; last_change: string } | null;
  features: Record<string, number | null>;
  note: string;
}

export interface VwapLine {
  anchor: string;
  available: boolean;
  reason?: string;
  vwap?: number;
  position?: "above" | "below" | "at";
  close_vs_vwap_atr?: number | null;
  known_from?: string | null;
  bands?: Record<string, number>;
  events?: { ts: string; event: string }[];
}

export interface VwapOut {
  availability: "available" | "unavailable";
  reason?: string;
  price_basis?: string;
  lines?: VwapLine[];
}

export interface ProfileOut {
  availability: "available" | "unavailable";
  reason?: string;
  method?: string;
  coarse?: boolean;
  acceptance_vs_prior?: string | null;
  profiles?: { profile: string; poc: number; val: number; vah: number; developing: boolean; bars: number }[];
}

export interface TradabilityOut {
  currency: string;
  tradable: boolean | null;
  blocking_reasons: string[];
  avg_traded_value_20?: number | null;
  capacity_per_bar?: number | null;
  participation?: number;
  gaps: { share_ge_threshold: number | null; threshold_atr: number; max_atr: number | null };
  unavailable: Record<string, string>;
}

export interface FindingOut {
  module: string;
  name: string;
  kind: string;
  status: "provisional" | "confirmed" | "failed" | "retrospective" | "n/a";
  detected_at: string | null;
  confirmed_at: string | null;
  direction: "bullish" | "bearish" | "neutral" | null;
  invalidation: string | null;
  invalidation_price?: number | null;
  details?: Record<string, unknown>;
}

export interface SetupDetails {
  family: string;
  side: "long" | "short";
  entry_reference: number;
  entry_zone: [number, number];
  targets: { price: number; method: string }[];
  reward_to_risk: number | null;
  reward_to_risk_after_costs: number | null;
  horizon_bars: number;
  expires_in_bars: number;
  supporting: string[];
  contradicting: string[];
  validation: { label: string; n?: number; net_mean?: number | null; p_holm?: number | null };
  notes: string[];
}

export interface ValidationRow {
  family: string;
  direction: string;
  label: string;
  n?: number;
  net_mean?: number;
  net_mean_ci95?: [number, number];
  excess_mean?: number;
  win_rate?: number;
  win_rate_ci95?: [number, number] | null;
  p?: number | null;
  p_holm?: number;
  mfe_atr_median?: number;
  mae_atr_median?: number;
  reason?: string;
}

export interface ModuleOut {
  module: string;
  availability: "available" | "insufficient" | "unavailable" | "not_applicable";
  reason: string | null;
  findings: FindingOut[];
}

export interface LibraryRow {
  name: string;
  params: string;
  family: string;
  warmup: number;
  value: number | null;
  unit: string;
}

export interface Technical {
  instrument_id: number;
  data_quality?: DataQuality;
  structure?: StructureOut | null;
  zones?: Zone[];
  regime?: RegimeOut | null;
  indicator_library?: LibraryRow[];
  vwap?: VwapOut | null;
  volume_profile?: ProfileOut | null;
  tradability?: TradabilityOut | null;
  modules?: ModuleOut[];
  elliott?: { availability: string; reason?: string; summary?: string; note?: string } | null;
  validation?: {
    availability: string;
    reason?: string;
    horizon_bars?: number;
    tests?: number;
    results?: ValidationRow[];
    method?: string;
    survivorship?: string;
    lookahead?: { checked: boolean; identical?: boolean; cut?: string };
  } | null;
  confluence?: {
    groups: { group: string; vote: string; families: string[] }[];
    bullish: number;
    bearish: number;
    neutral: number;
    unavailable: number;
    note: string;
  } | null;
  cycles?: {
    autocorrelation: { available: boolean; significant_lags?: number[]; ljung_box_p?: number };
    cycle: { dominant: { period: number; fisher_p: number } | null; stable: boolean };
    seasonality: Record<string, { effects: { group: string }[] }>;
  } | null;
  relative?: {
    availability: string;
    reason?: string;
    benchmark?: string;
    leadership?: string;
    beta?: number | null;
    downside_beta?: number | null;
    cross_asset?: string;
    correlation_last_60?: number;
  } | null;
  fibonacci?: {
    legs: {
      leg: string;
      direction: string;
      from: { price: number };
      to: { price: number };
      levels: { kind: string; ratio: number; price: number; confluence: string[] }[];
    }[];
  } | null;
  methodology?: { calc_version: string; config_hash: string };
  timeframe: Timeframe;
  adjusted: boolean;
  as_of: string | null;
  bars_used: number;
  freshness: string;
  last_close?: number;
  source_notes: string[];
  warnings: string[];
  indicators: { name: string; params: string; value: number | null; unit: string }[];
  trend: StateOut | null;
  momentum: StateOut | null;
  volatility: {
    atr14: number | null;
    atr_pct: number | null;
    realized_vol_20: number | null;
    annualized: boolean;
    periods_per_year: number | null;
  } | null;
  volume: { available: boolean; reason?: string; relative_volume_20?: number | null } | null;
  levels: {
    price: number;
    kind: "support" | "resistance";
    touches: number;
    last_touch: string;
    distance_pct: number;
  }[];
  breakouts: { ts: string; direction: "up" | "down"; level: number; status: string; bars_since: number }[];
  relative_strength: {
    benchmark: string | null;
    reason?: string;
    excess_return_pct: Record<string, number | null>;
  } | null;
  liquidity: { avg_traded_value_20: number | null; currency: string; note: string } | null;
  overlays: Record<string, Point[]>;
}

export interface Mtf {
  agreement: string;
  alignment?: {
    directions: Record<string, string>;
    dominant: { timeframe: string; direction: string } | null;
    countertrend: string[];
    conflicts: string[];
  };
  timeframes: {
    timeframe: Timeframe | "1w" | "1mo";
    derived_from?: string;
    direction?: string | null;
    structure?: { state: string; bias_from_breaks: string | null } | null;
    regime?: { trend: string; volatility: string } | null;
    trend: StateOut | null;
    bars: number;
    freshness: string;
  }[];
}

export interface CostsIn {
  fee_bps: number;
  spread_bps: number;
  slippage_bps: number;
  funding_bps_per_day: number;
  sell_extra_bps: number;
}

export interface StrategyInfo {
  name: string;
  description: string;
  defaults: Record<string, number | string>;
  grid: Record<string, number | string>[];
}

export interface BacktestDefaults {
  costs: CostsIn;
  constraints: { allow_short: boolean; skip_locked: boolean };
  notes: string[];
}

export interface SharpeOut {
  value: number | null;
  std_error: number | null;
  ci95: [number, number] | null;
  n: number;
}

export interface BtMetrics {
  total_return: number;
  cagr: number | null;
  volatility: number | null;
  sharpe: SharpeOut;
  mean_return_annualized_ci95: [number, number] | null;
  max_drawdown: number;
  longest_drawdown_days: number;
  trades_closed: number;
  trades_open: number;
  win_rate: number | null;
  payoff_ratio: number | null;
  expectancy_per_trade: number | null;
  profit_factor: number | null;
  exposure: number;
  turnover: number;
  costs_paid: number;
  blocked_executions: number;
  bars: number;
}

export interface BacktestSummary {
  id: number;
  instrument_id: number;
  timeframe: Timeframe;
  strategy: string;
  params: Record<string, number | string>;
  costs: CostsIn;
  constraints: { allow_short: boolean; skip_locked: boolean };
  adjusted: boolean;
  data_start: string;
  data_end: string;
  bars: number;
  code_version: string | null;
  created_at: string | null;
  total_return?: number;
  sharpe?: number | null;
  max_drawdown?: number;
  trades_closed?: number;
}

export interface Backtest extends BacktestSummary {
  metrics: BtMetrics;
  benchmark: BtMetrics;
  regimes: { regime: string; bars: number; share: number; mean_return_annualized: number | null; sharpe: number | null }[];
  walk_forward: {
    folds: { fold: number; train: [string, string]; test: [string, string]; params: Record<string, unknown>;
             in_sample_sharpe: number | null; out_of_sample_sharpe: number | null; out_of_sample_return: number }[];
    out_of_sample?: { bars: number; total_return: number; sharpe: SharpeOut; max_drawdown: number };
    mean_in_sample_sharpe?: number | null;
    param_stability?: boolean;
    reason?: string;
  } | null;
  trades: { side: string; entry_ts: string; entry_price: number; exit_ts: string | null;
            exit_price: number | null; net_return: number | null; bars: number }[];
  equity: { t: number; strategy: number; benchmark: number }[];
  warnings: string[];
  notes: string[];
  periods_per_year: number | null;
}

export interface QuantStats {
  bars: number;
  periods_per_year?: number | null;
  annualized_return?: number | null;
  volatility?: number | null;
  sharpe?: SharpeOut;
  mean_return_annualized_ci95?: [number, number] | null;
  drawdown?: { max_drawdown: number; peak: string | null; trough: string | null; recovery: string | null; longest_days: number };
  tail_risk?: { level: number; var_historical: number | null; es_historical: number | null; var_normal: number | null; n: number; tail_obs: number }[];
  beta?: { benchmark: string | null; beta?: number | null; correlation?: number | null; n?: number; reason?: string };
  distribution?: { n: number; skew: number; excess_kurtosis: number };
  data_breaks?: { rule: string; excluded: { date: string; log_return: number }[] } | null;
  warnings: string[];
}

export interface LlmModel {
  id: string;
  tier: "strong" | "fast";
  quality: number;
  context: number;
  rpm: number | null;
  rpd: number | null;
  verified: boolean;
  paid?: boolean;
  circuit_open: boolean;
  usage_24h: { calls: number; errors: number; avg_latency_ms?: number | null };
}

export interface LlmProvider {
  code: string;
  name: string;
  configured: boolean;
  key_env: string;
  extra_env: string[];
  status: string;
  checked_at: string | null;
  detail: string | null;
  models: LlmModel[];
  data_use: string;
  free_note: string;
  keys_url: string;
  custom?: boolean;
}

export interface LlmPolicy {
  free_only: boolean;
  prefer_free: boolean;
  paid_providers_enabled: string[];
  paid_daily_token_cap: number;
  paid_tokens_24h: Record<string, number>;
  config_errors: string[];
}

export interface LlmCallRow {
  at: string;
  provider: string;
  model: string;
  task: string;
  status: string;
  error_kind: string | null;
  http_status: number | null;
  latency_ms: number | null;
  tokens: number;
}

export interface WorkflowRunOut {
  id: number;
  kind: string;
  status: string;
  error: string | null;
  created_at: string | null;
  tasks: { name: string; status: string; attempts: number; provider: string | null; model: string | null;
           error: string | null; output: Record<string, unknown> | null }[];
}

export interface CitedOut {
  text: string;
  evidence: string[];
}

export interface LevelOut {
  price: number | null;
  description: string;
  evidence: string[];
}

export interface AgentReportBody {
  bias: "bullish" | "bearish" | "neutral" | "insufficient_evidence";
  confidence: number;
  horizon: string;
  summary: string;
  key_points: CitedOut[];
  risks: CitedOut[];
  invalidation_conditions: string[];
  missing_information: string[];
  assumptions: string[];
  trend_by_timeframe?: Record<string, string>;
  entry_candidates?: LevelOut[];
  stop_candidates?: LevelOut[];
  targets?: LevelOut[];
  liquidity_concerns?: string[];
  statistical_evidence?: CitedOut[];
  probability_statements?: CitedOut[];
  robustness?: string;
  model_limitations?: string[];
  thesis?: string;
  catalysts?: CitedOut[];
  forecast_summary?: CitedOut[];
  reliability?: "demonstrated" | "weak" | "none";
  reliability_reason?: string;
}

export interface AgentReportRow {
  id: number;
  agent: "technical" | "quantitative" | "fundamental" | "forecast";
  status: "ok" | "failed" | "skipped";
  report: AgentReportBody | null;
  provider: string | null;
  model: string | null;
  cached_from: number | null;
  error: string | null;
  evidence?: { items: { id: string; statement: string; source: string; as_of: string | null }[];
               missing: string[]; notes: string[] };
}

export interface AgentRun extends WorkflowRunOut {
  reports: AgentReportRow[];
  models?: ModelPreferences | null;
}

export type ModelRole = "technical" | "quantitative" | "fundamental" | "forecast" | "board";
export interface ModelChoice { provider: string; model: string }
export type ModelPreferences = Record<ModelRole, ModelChoice | null>;

export interface ModelOption {
  provider: string;
  provider_name: string;
  model: string;
  tier: "strong" | "fast";
  quality: number;
  paid: boolean;
  configured: boolean;
  provider_status: string;
  confirmed: boolean;
  selectable: boolean;
  blocked_reason: string | null;
}

export interface ModelPreferencesOut {
  roles: ModelRole[];
  preferences: ModelPreferences;
  options: ModelOption[];
}

export interface BoardCase {
  thesis: string;
  arguments: CitedOut[];
  counterpoints: CitedOut[];
  would_be_wrong_if: string[];
  confidence: number;
}

export interface BoardFinding {
  description: string;
  involves: string[];
  evidence: string[];
}

export interface BoardSynthesis {
  decision: "BUY / LONG CANDIDATE" | "SELL / SHORT CANDIDATE" | "WAIT" | "NO TRADE" | "ANALYSIS INCOMPLETE";
  confidence: number;
  horizon: string;
  summary: string;
  reasoning: CitedOut[];
  bull_case: string;
  bear_case: string;
  unresolved_disagreements: { topic: string; positions: string[]; evidence: string[]; would_resolve: string }[];
  key_uncertainties: string[];
  invalidation_conditions: string[];
  what_would_change_decision: string[];
}

export interface BoardRun extends WorkflowRunOut {
  analysis_run_id: number;
  models?: ModelPreferences | null;
  facts: { biases: Record<string, string>; max_confidence: number; shortable: boolean; checks: string[] } | null;
  stages: {
    bull?: BoardCase;
    bear?: BoardCase;
    review?: { contradictions: BoardFinding[]; weak_assumptions: BoardFinding[]; missing_evidence: string[];
               questions: { to: string; question: string }[] };
    clarify?: { to: string; question: string; answerable: boolean; answer: string; evidence: string[];
                revised_bias: string | null; revised_confidence: number | null }[];
    bull_rebuttal?: { rebuttals: CitedOut[]; concessions: string[]; revised_confidence: number };
    bear_rebuttal?: { rebuttals: CitedOut[]; concessions: string[]; revised_confidence: number };
  };
  decision: { id: number; decision: BoardSynthesis["decision"]; confidence: number; synthesis: BoardSynthesis;
              provider: string | null; model: string | null; created_at: string | null } | null;
}

export interface RiskSettings {
  capital: Record<string, number>;
  risk_per_trade_pct: number | null;
  max_position_pct: number | null;
  max_total_exposure_pct: number | null;
  max_leverage: number | null;
  min_reward_risk: number | null;
  max_adv_pct: number | null;
  allow_short: boolean;
  entry_valid_bars: number | null;
  max_holding_bars: number | null;
  max_portfolio_var_pct?: number | null;
  max_portfolio_es_pct?: number | null;
  max_concentration_pct?: number | null;
}

export interface PlanLevel { price: number; method: string }

export interface TradePlanBody {
  status: "plan" | "no_trade";
  reason?: string;
  board_decision: string | null;
  decision_as_of: string | null;
  direction?: "long" | "short";
  setup?: string;
  as_of?: string;
  last_close?: number;
  atr14?: number;
  entry?: { reference: number; zone: [number, number]; method: string };
  stop?: PlanLevel;
  targets?: PlanLevel[];
  economics?: { risk: number; reward: number; rr_before_costs: number | null; rr_after_costs: number | null;
                round_trip_cost_pct: number; cost_note: string; loss_at_stop: number };
  size?: { quantity: number; notional: number; currency: string; loss_at_stop: number;
           loss_at_stop_pct_of_capital: number; leverage: number; binding_cap: string } | null;
  exits?: { entry_valid_bars: number | null; max_holding_bars: number | null; holding_period: string;
            cancel_if: string[]; invalidation: string[] };
  events?: { date: string; title: string; url: string | null }[];
  events_note?: string;
  limitations?: string[];
  setup_evidence?: {
    availability: string;
    live_setups: { name: string; status: string; signal: string; validation: string;
                   rr_after_costs: number | null }[];
    family_labels: Record<string, string>;
    note: string;
  };
}

export interface RiskCheck { check: string; passed: boolean; severity: "veto" | "warn"; detail: string }

export interface TradePlanRow {
  id: number;
  status: "plan" | "no_trade";
  direction: string | null;
  approved: boolean;
  plan: TradePlanBody;
  risk: { approved: boolean; vetoes: number; checks: RiskCheck[]; evaluated_at: string };
  created_at: string | null;
}

export interface PaperEvent { ts: string; kind: string; message: string; price: number | null }

export interface PaperPosition {
  id: number;
  plan_id: number;
  instrument_id: number;
  symbol: string;
  name: string;
  name_fa: string | null;
  direction: "long" | "short";
  currency: string;
  status: "pending" | "open" | "closed" | "cancelled";
  quantity: number;
  entry_zone: [number, number];
  stop: number;
  target: number;
  fill_price: number | null;
  fill_ts: string | null;
  exit_price: number | null;
  exit_ts: string | null;
  exit_reason: string | null;
  bars_held: number;
  bars_waiting: number;
  last_close: number | null;
  net_pnl: number | null;
  costs: number | null;
  unrealized: boolean;
  r_multiple: number | null;
  risk_amount: number;
  notional: number;
  events: PaperEvent[];
  last_bar_ts: string;
}

export interface PaperPerformance {
  currency: string;
  closed_trades: number;
  wins: number;
  win_rate: number | null;
  realized_net: number;
  avg_r: number | null;
  open_positions: number;
  unrealized_net: number;
  exposure: number;
  note: string;
}

export interface MonitorSummary {
  positions: number;
  events: number;
  refreshed: string[];
  refresh_errors: string[];
}

export interface MonitorStatus {
  workflow_runs_7d: Record<string, number>;
  recent_runs: { id: number; kind: string; subject: string | null; status: string; error: string | null;
                 created_at: string | null }[];
  llm_calls_24h: Record<string, { ok: number; error: number }>;
  last_monitor: (MonitorSummary & { at: string }) | null;
  unacknowledged_alerts: number;
}

export interface AlertRow {
  id: number;
  level: "info" | "warn" | "error";
  kind: string;
  message: string;
  instrument_id: number | null;
  position_id: number | null;
  acknowledged: boolean;
  created_at: string | null;
}

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
  }
}

async function request<T>(
  method: "GET" | "POST",
  path: string,
  params?: Record<string, string | undefined>,
  okStatuses: number[] = [],
): Promise<T> {
  const qs = new URLSearchParams();
  for (const [k, v] of Object.entries(params ?? {})) if (v) qs.set(k, v);
  const url = `/api${path}${qs.size ? `?${qs}` : ""}`;
  const res = await fetch(url, { method, headers: { Accept: "application/json" } });
  // Some endpoints return a meaningful body with an error status (e.g. degraded health).
  if (!res.ok && !okStatuses.includes(res.status)) {
    const body = await res.json().catch(() => null);
    const detail = typeof body?.detail === "string" ? body.detail : res.statusText;
    throw new ApiError(res.status, `${detail} (HTTP ${res.status})`);
  }
  return res.json() as Promise<T>;
}

async function post<T>(path: string, body: unknown, method: "POST" | "PUT" = "POST"): Promise<T> {
  const res = await fetch(`/api${path}`, {
    method,
    headers: { Accept: "application/json", "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok) {
    const data = await res.json().catch(() => null);
    const detail =
      typeof data?.detail === "string"
        ? data.detail
        : Array.isArray(data?.detail)
          ? data.detail.map((d: { msg?: string }) => d.msg).join("; ")
          : res.statusText;
    throw new ApiError(res.status, `${detail} (HTTP ${res.status})`);
  }
  return res.json() as Promise<T>;
}

const get = <T>(path: string, params?: Record<string, string | undefined>) =>
  request<T>("GET", path, params);

export interface SmilePoint { strike: number; right: string; k: number; iv: number; delta: number; otm: boolean }

export interface SviFit {
  status: "fitted" | "rejected" | "not_fitted" | "failed";
  reason?: string;
  rmse_iv?: number;
  flags?: string[];
  butterfly_ok?: boolean;
  fit_k_range?: [number, number];
  fitted_iv?: { k: number; iv: number }[];
  dropped?: { k: number; iv: number }[];
}

export interface VolExpiry {
  expiry: string;
  days: number;
  T_years: number;
  smile: {
    n: number;
    points: SmilePoint[];
    atm_iv?: number | null;
    atm_basis?: string | null;
    skew_slope?: number;
    curvature?: number;
    rr25?: number;
    bf25?: number;
    excluded?: Record<string, number>;
  };
  svi: SviFit;
  realized: { available: boolean; reason?: string; window_days?: number; close_to_close?: number;
              parkinson?: number | null; yang_zhang?: number | null; note?: string | null };
  atm_iv_minus_realized?: number;
}

export interface VolReport {
  symbol: string;
  as_of: string;
  rate_curve: { curve?: string; kind?: string; available?: boolean; reason?: string };
  expiries: VolExpiry[];
  term_structure: { n: number; shape?: string; slope_per_year?: number; front_back?: number;
                    total_variance_increasing?: boolean; reason?: string };
  calendar_svi: { checked: boolean; ok?: boolean; reason?: string };
  iv_stats: { available: boolean; reason?: string; n?: number; current?: number; rank?: number | null;
              percentile?: number; min?: number; median?: number; max?: number; definition?: string };
  iv_history: { series: { date: string; iv: number; symbol: string; T_years: number }[];
                excluded_before?: string | null; basis?: string };
  notes: string[];
}

export interface ChainRow {
  id: number;
  symbol: string;
  right: "call" | "put";
  strike: number;
  expiry: string;
  status: string;
  quotes: { bid: number | null; ask: number | null; mid: number | null; last?: number } | null;
  quote_flags: string[] | null;
  iv: Record<string, number | null>;
  greeks_per_contract: { delta: number | null; gamma: number | null; vega_pct: number | null;
                         theta_day: number | null } | null;
  /** value added if the contract were American (exercise style unverified); lattice estimate */
  american_premium?: number | null;
  model?: string | null;
  spot?: number | null;
}

export interface ChainValuation {
  as_of: string;
  contracts: ChainRow[];
  parity: { expiry: string; strike: number; consistent: boolean; gap_beyond_costs: number }[];
  status_counts: Record<string, number>;
  notes: string[];
}

export interface StrategyTemplate {
  strikes: number;
  expiries: number;
  legs: { kind: string; right: string | null; ratio: number }[];
}

export interface StrategyIn {
  template: string;
  strikes: number[];
  expiries: string[];
  qty: number;
  direction: "long" | "short";
  basis: "executable" | "mid";
  option_fee_bps?: number | null;
  check_limits?: boolean;
}

export interface StrategyLeg {
  kind: "option" | "underlying";
  symbol: string;
  qty: number;
  right?: string;
  strike?: number;
  expiry?: string;
  entry?: number;
  entry_basis?: string;
  sigma?: number | null;
  fee?: number;
  american_premium?: number | null;
  quotes?: { bid: number | null; ask: number | null; mid: number | null } | null;
}

export interface StrategyResult {
  status: string;
  reason: string | null;
  warnings: string[];
  assumptions: string[];
  value: {
    legs: StrategyLeg[];
    basis: string;
    spot?: number;
    premium?: { net_option_premium: number; type: string; fees: number; entry_cost: number };
    expiry?: {
      at_years: number; basis: string; exact: boolean; breakevens: number[];
      max_profit: number | null; max_loss: number | null;
      unbounded_profit: boolean; unbounded_loss: boolean;
    };
    chart?: { spot: number[]; at_expiry: number[]; today: number[] | null; today_reason?: string };
    greeks?: Record<string, number> | null;
    scenarios?: {
      spot_shocks: number[]; days: number[];
      rows: { day: number; vol_shift: number; pnl: number[] }[];
    } | null;
    pnl_now_at_model?: number;
    limits?: {
      checked: boolean; reason?: string; band_pct?: number;
      underlying_band?: { min: number; max: number };
      sessions_needed_per_shock?: number[] | null;
    };
  };
}

export interface VolModel {
  label: string;
  status: string;
  reason?: string;
  qlike?: number;
  mse?: number;
  refits?: number;
  failed_refits?: number;
  persistence?: { min: number; median: number; max: number } | null;
  vs_ewma?: { mean_diff: number; stat: number | null; p: number | null } | null;
}

export interface VolHorizon {
  sigma_annual: number | null;
  sigma_horizon: number;
}

export interface VolForecast {
  symbol: string;
  periods_per_year: number | null;
  evaluation: {
    available: boolean;
    reason?: string;
    oos: number;
    oos_start: string;
    refit_every: number;
    target: string;
    models: Record<string, VolModel>;
    preferred: string;
    preferred_reason: string;
    data_quality: { excluded: { date: string; log_return_pct: number }[]; locked_share?: number };
  };
  term_structure: {
    available: boolean;
    reason?: string;
    fits: Record<string, { status: string; implausible?: boolean }>;
    horizons: { days: number; [model: string]: number | VolHorizon }[];
  };
  options: { expiry: string; days: number; atm_iv: number | null; forecast_annual: number | null;
             iv_minus_forecast: number | null }[];
  notes: string[];
}

export interface FundingWindow {
  days: number; n: number; complete: boolean; sum: number | null; annualized: number | null;
  positive_share: number | null; min: number | null; max: number | null;
}

export interface PerpetualReport {
  symbol: string;
  convention: string;
  funding: {
    available: boolean; reason?: string; n: number; first: string; interval_hours: number | null;
    gaps: number; last: { ts: string; rate: number }; windows: FundingWindow[];
    series: { ts: string; rate: number }[];
  };
  latest: {
    ts: string; last: number | null; mark: number | null; index: number | null;
    premium_mark_vs_index: number | null; open_interest_contracts: number | null;
    open_interest_value: number | null; volume_24h: number | null;
  } | null;
  open_interest_history?: { n: number; note: string };
  basis: {
    available: boolean; reason?: string; spot?: string; stale?: boolean;
    last?: { date: string; basis: number }; mean_90?: number; min_90?: number; max_90?: number;
  };
  notes: string[];
}

type Maybe<T> = { available: true } & T | { available: false; reason: string };

export interface VarBacktest {
  available: boolean; reason?: string; exceptions: number; expected: number;
  kupiec: { lr: number; p: number }; christoffersen_independence: { lr: number; p: number };
}

export interface OosMethod {
  available: boolean; reason?: string; annual_return?: number | null; volatility?: number;
  sharpe?: number | null; max_drawdown?: number; avg_turnover?: number; costs_paid?: number;
  risk?: {
    var_es: Record<string, Maybe<{ var: number; es: number }>>;
    backtests: Record<string, VarBacktest>;
    worst: { periods: number; start: string; end: string; return: number }[];
  };
}

export interface ConstructResult {
  base_currency: string; frequency: string; periods: number; first: string; last: string;
  level: number;
  assets: { symbol: string; fx: string[]; excluded_breaks: string[] }[];
  full_sample: Record<string, {
    available: boolean; reason?: string; weights?: Record<string, number>;
    risk_contributions?: Record<string, number>; volatility?: number; shrinkage?: number;
    episodes?: { episode: string; window: string[]; covered: boolean; portfolio?: number }[];
  }>;
  out_of_sample: { available: false; reason: string }
    | { window: number; rebalance: number; start: string; methods: Record<string, OosMethod> };
  notes: string[];
}

export interface HoldingsResult {
  base: string; level: number; total_value: number; gross_delta_exposure: number;
  holdings: { id: number; symbol: string; qty: number; price: number; price_basis: string; currency: string;
              value: number; delta_exposure: number; model: string | null; sigma: number | null }[];
  concentration: { factor: string; net_exposure: number; share_of_gross: number | null }[];
  scenarios: { available: false; reason: string } | {
    available: true; frequency: string; periods: number; var: number; es: number;
    var_pct_of_value: number | null; method: string; worst: { date: string; pnl: number }[];
  };
  episodes: { episode: string; covered: boolean; pnl?: number }[];
  user_shock?: { total: number; positions: { symbol: string; pnl: number }[] };
  fx: string[];
}

export interface Experiment<R = Record<string, unknown>> {
  id: number;
  kind: string;
  params: Record<string, unknown>;
  summary: Record<string, string | number | boolean | null>;
  data_start: string;
  data_end: string;
  n_obs: number;
  code_version: string | null;
  rerun_of: number | null;
  created_at: string | null;
  result?: R;
}

export interface TimeSeriesReport {
  available: boolean; reason?: string; symbol: string; n: number;
  stationarity: Record<"log_price" | "log_returns", {
    adf: { stat: number; p: number; lags: number };
    kpss: { stat: number; p: number; p_at_table_bound: boolean };
    verdict: string;
  }>;
  breaks: {
    cusum_mean: { stat: number; p: number; stable: boolean };
    variance_regimes: { start: string; end: string; n: number; sd: number }[];
  };
  arima: { available: boolean; reason?: string; order: number[]; oos: number; r2_oos: number;
           mse_model: number; mse_random_walk: number; dm_vs_random_walk: { p: number | null };
           direction: { hits: number; n: number; p: number | null; informative: boolean } };
  data_quality: { excluded: { date: string }[] };
}

export interface CointegrationReport {
  available: boolean; reason?: string; n: number; tests: number; frequency: string; base_currency: string;
  pairs: { y: string; x: string; p: number; p_bh: number; p_bonferroni: number; hedge_ratio: number;
           half_life: number | null; z_now: number | null; credible: boolean;
           holdout: { adf_p: number; holds: boolean } }[];
  johansen?: { rank_trace: number; rank_max_eig: number };
  notes: string[];
}

export const api = {
  health: () => request<Health>("GET", "/health", undefined, [503]),
  instruments: (q?: string, assetClass?: AssetClass) =>
    get<Page<Instrument>>("/instruments", { q: q || undefined, asset_class: assetClass }),
  instrument: (id: number) => get<Instrument>(`/instruments/${id}`),
  technical: (id: number, timeframe: Timeframe, adjusted: boolean, window = 500) =>
    get<Technical>(`/instruments/${id}/analysis/technical`, {
      timeframe,
      adjusted: String(adjusted),
      window: String(window),
    }),
  quant: (id: number, timeframe: Timeframe) =>
    get<QuantStats>(`/instruments/${id}/analysis/quant`, { timeframe }),
  strategies: () => get<StrategyInfo[]>("/backtest/strategies"),
  backtestDefaults: (id: number) => get<BacktestDefaults>(`/instruments/${id}/backtest/defaults`),
  backtests: (id: number) => get<BacktestSummary[]>("/backtests", { instrument_id: String(id) }),
  backtest: (id: number) => get<Backtest>(`/backtests/${id}`),
  runBacktest: (body: {
    instrument_id: number;
    timeframe: Timeframe;
    strategy: string;
    params: Record<string, number | string>;
    costs: CostsIn;
    allow_short: boolean;
    walk_forward: boolean;
  }) => post<Backtest>("/backtests", body),
  mtf: (id: number) => get<Mtf>(`/instruments/${id}/analysis/mtf`),
  capabilities: (id: number) => get<Capabilities>(`/instruments/${id}/capabilities`),
  bars: (id: number, timeframe: Timeframe, adjusted = false) =>
    get<BarSeries>(`/instruments/${id}/bars`, {
      timeframe,
      adjusted: adjusted ? "true" : undefined,
    }),
  // A failed fetch still returns its report (HTTP 502), which the UI shows.
  refreshBars: (id: number, timeframe: Timeframe, full = false) =>
    request<FetchReport>(
      "POST",
      `/instruments/${id}/bars/refresh`,
      { timeframe, full: full ? "true" : undefined },
      [502],
    ),
  marketVenues: () => get<MarketVenue[]>("/marketdata/venues"),
  checkVenue: (code: string) => request<VenueCheck>("POST", `/marketdata/venues/${code}/check`),
  syncVenue: (code: string) => request<SyncResult>("POST", `/marketdata/venues/${code}/sync`),
  addInstrument: (code: string, symbol: string) =>
    request<Instrument>("POST", `/marketdata/venues/${code}/instruments`, { symbol }),
  llmProviders: () => get<LlmProvider[]>("/llm/providers"),
  llmPolicy: () => get<LlmPolicy>("/llm/policy"),
  llmCheck: () => request<LlmProvider[]>("POST", "/llm/providers/check"),
  llmCalls: () => get<LlmCallRow[]>("/llm/calls", { limit: "50" }),
  runSelftest: () => request<WorkflowRunOut>("POST", "/workflows/selftest"),
  workflow: (id: number) => get<WorkflowRunOut>(`/workflows/${id}`),
  resumeWorkflow: (id: number) => request<WorkflowRunOut>("POST", `/workflows/${id}/resume`),
  // Model choice per run; omitted = the saved defaults.
  runAgents: (id: number, force = false, models?: ModelPreferences) =>
    post<WorkflowRunOut>(`/instruments/${id}/agents/run${force ? "?force=true" : ""}`, models ? { models } : {}),
  agentRun: (runId: number) => get<AgentRun>(`/agent-runs/${runId}`),
  agentRuns: (id: number) => get<WorkflowRunOut[]>(`/instruments/${id}/agent-runs`, { limit: "1" }),
  openPaper: (planId: number) => request<PaperPosition>("POST", `/trade-plans/${planId}/paper`),
  paperPositions: (status?: string) => get<PaperPosition[]>("/paper/positions", { status }),
  closePaper: (id: number) => request<PaperPosition>("POST", `/paper/positions/${id}/close`),
  paperPerformance: () => get<PaperPerformance[]>("/paper/performance"),
  runMonitor: (refresh = true) =>
    request<MonitorSummary>("POST", "/monitor/run", { refresh: refresh ? "true" : "false" }),
  monitorStatus: () => get<MonitorStatus>("/monitor/status"),
  alerts: (unacknowledged = false) =>
    get<AlertRow[]>("/alerts", { unacknowledged: unacknowledged ? "true" : undefined }),
  ackAlerts: (alertId?: number) =>
    request<{ acknowledged: number }>("POST", "/alerts/acknowledge", {
      alert_id: alertId == null ? undefined : String(alertId),
    }),
  startBoard: (analysisRunId: number, force = false, models?: ModelPreferences) =>
    post<WorkflowRunOut>(`/agent-runs/${analysisRunId}/board${force ? "?force=true" : ""}`, models ? { models } : {}),
  modelPreferences: () => get<ModelPreferencesOut>("/llm/preferences"),
  saveModelPreferences: (prefs: ModelPreferences) =>
    post<ModelPreferencesOut>("/llm/preferences", prefs, "PUT"),
  boardFor: (analysisRunId: number) => get<BoardRun | null>(`/agent-runs/${analysisRunId}/board`),
  boardRun: (runId: number) => get<BoardRun>(`/board-runs/${runId}`),
  riskSettings: () => get<{ settings: RiskSettings; required: string[] }>("/risk/settings"),
  saveRiskSettings: (body: RiskSettings) =>
    post<{ settings: RiskSettings; required: string[] }>("/risk/settings", body, "PUT"),
  buildPlan: (id: number) => request<TradePlanRow>("POST", `/instruments/${id}/trade-plan`),
  tradePlans: (id: number) => get<TradePlanRow[]>(`/instruments/${id}/trade-plans`, { limit: "1" }),
  optionVolatility: (id: number) => get<VolReport>(`/instruments/${id}/options/volatility`),
  optionChain: (id: number) => get<ChainValuation>(`/instruments/${id}/options/valuation`),
  syncOptions: () => request<Record<string, unknown>>("POST", "/derivatives/tse/sync"),
  volForecast: (id: number) => get<VolForecast>(`/instruments/${id}/analysis/volatility-forecast`),
  perpetual: (id: number) => get<PerpetualReport>(`/instruments/${id}/perpetual`),
  syncPerpetual: (id: number) =>
    request<Record<string, unknown>>("POST", `/instruments/${id}/perpetual/sync`),
  portfolioConstruct: (body: Record<string, unknown>) => post<ConstructResult>("/portfolio/construct", body),
  portfolioHoldings: (body: Record<string, unknown>) => post<HoldingsResult>("/portfolio/holdings", body),
  runExperiment: <R,>(kind: string, params: Record<string, unknown>) =>
    post<Experiment<R>>("/experiments", { kind, params }),
  experiments: (kind?: string) => get<Experiment[]>("/experiments", { kind }),
  rerunExperiment: (id: number) =>
    post<{ experiment: Experiment; comparison: { reproduced: boolean; code_changed: boolean;
      data_range_same: boolean; differences: Record<string, { original: unknown; rerun: unknown }> } }>(
      `/experiments/${id}/rerun`, {}),
  strategyTemplates: () => get<Record<string, StrategyTemplate>>("/strategies/templates"),
  analyzeStrategy: (id: number, body: StrategyIn) =>
    post<StrategyResult>(`/instruments/${id}/strategies`, body),
  optionHistory: (id: number) => request<Record<string, unknown>>("POST", `/instruments/${id}/options/history`),
  checkCodal: () => request<VenueCheck>("POST", "/disclosures/check"),
  disclosures: (id: number) =>
    get<{ items: Disclosure[]; source: string; note: string }>(`/instruments/${id}/disclosures`),
  refreshDisclosures: (id: number, pages = 1) =>
    request<{ stored: number; total_at_source: number }>(
      "POST",
      `/instruments/${id}/disclosures/refresh`,
      { pages: String(pages) },
    ),
};

export const fmtUtc = (iso: string | null) =>
  iso ? `${iso.slice(0, 16).replace("T", " ")} UTC` : "—";
