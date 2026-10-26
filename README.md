# Forsyn

Multi-asset market research and paper-trading decision support. Personal, single-user, runs locally.
**Research and paper trading only; no live order execution.** Current progress: [PROJECT_STATUS.md](PROJECT_STATUS.md).

## Layout

| Path | Contents |
|---|---|
| `backend/` | FastAPI + SQLAlchemy 2 + Alembic (Python ≥ 3.12) |
| `frontend/` | React + TypeScript + Vite + Tailwind (shadcn/ui conventions) |
| `docker-compose.yml` | PostgreSQL 17, bound to `127.0.0.1` |

## Setup (Windows, PowerShell)

Prerequisites: Python 3.12+, Node 22+, Docker Desktop.

```powershell
Copy-Item .env.example .env        # then set POSTGRES_PASSWORD and the matching DATABASE_URL
docker compose up -d               # start PostgreSQL

cd backend
python -m venv .venv
.venv\Scripts\python -m pip install -e ".[dev]"
.venv\Scripts\alembic upgrade head
.venv\Scripts\python -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload

cd ..\frontend                     # in a second terminal
npm install
npm run dev                        # http://localhost:5173 (proxies /api to :8000)
```

API docs: http://127.0.0.1:8000/docs

After the first setup, `powershell -ExecutionPolicy Bypass -File scripts\start.ps1` starts the
database, applies migrations and opens the API and UI in their own windows.

**Backups:** `scripts\backup.ps1` writes `backups\forsyn-<timestamp>.sql.gz` (git-ignored). The
restore steps are in the script header. A backup was test-restored with identical row counts.

## Security model

Forsyn is built for one user on one machine:
- The API, UI and database bind to `127.0.0.1` only. Keys stay in the backend `.env`, are never
  sent to the browser, and are masked in logs (URL credentials, `key=value`, Bearer tokens,
  common key formats, tracebacks).
- **DNS rebinding:** the API answers only to local host names (`FORSYN_ALLOWED_HOSTS`).
- **Cross-site requests:** a web page from another site cannot trigger writes such as starting
  AI runs or closing paper positions. Browser requests that change state are refused unless
  they come from a local origin. Scripts without an `Origin` header (curl) still work.
- Model output is only ever stored as validated reports. Plans are computed deterministically
  and gated, and trading is simulated.
- Dependencies are audited with `pip-audit` and `npm audit` (0 known vulnerabilities on
  2026-10-18).

There is no login, so don't expose the ports to a network. Data-source terms and reliability are
in [docs/DATA_SOURCES.md](docs/DATA_SOURCES.md).

## Tests

```powershell
cd backend;  .venv\Scripts\python -m pytest     # SQLite by default; set TEST_DATABASE_URL for Postgres
cd backend;  .venv\Scripts\ruff check app tests; .venv\Scripts\ruff format --check app tests
cd frontend; npm test; npm run lint; npm run build
```

Run the SQLite and PostgreSQL suites one after the other, not at the same time: parallel runs
contend for the same temporary files on Windows.

## Environment variables

All live in the repo-root `.env` (git-ignored); see `.env.example` for the full list and defaults.
Secrets stay in the backend: the browser talks only to the backend through the `/api` proxy.

| Variable | Purpose |
|---|---|
| `POSTGRES_USER/PASSWORD/DB/PORT` | docker-compose database |
| `DATABASE_URL` | SQLAlchemy URL used by the API and Alembic |
| `FORSYN_ENV`, `FORSYN_LOG_LEVEL`, `FORSYN_LOG_JSON` | runtime mode and logging |
| `FORSYN_API_HOST`, `FORSYN_API_PORT`, `FORSYN_CORS_ORIGINS` | API binding (keep loopback) |
| `FORSYN_ALLOWED_HOSTS` | host names the API answers to (default `127.0.0.1`, `localhost`, `::1`) |
| `FORSYN_CRYPTO_VENUES` | enabled crypto venues (JSON list) |
| `FORSYN_MARKETDATA_PROXY` | optional http/socks5 proxy for exchange requests |
| `FORSYN_IRAN_MARKETS` | enable TSE/IFB (TSETMC) and Codal (default `true`) |
| `FORSYN_IRAN_PROXY` | optional proxy for TSETMC/Codal/TGJU only |
| `FORSYN_YAHOO`, `FORSYN_YAHOO_SYMBOLS` | enable Yahoo; override its default symbol list |
| `FORSYN_FORECAST_ENABLED` | local Kronos forecast analyst (default `true`; needs PyTorch) |
| `FORSYN_TECHNICAL_CONFIG` | JSON overrides for technical thresholds (see `backend/app/analysis/config.py`) |
| `FORSYN_PAPER_MONITOR_MINUTES` | paper-trading monitor interval (default 60; `0` = manual only) |
| `TEST_DATABASE_URL` | optional Postgres for tests |
| `FORSYN_LIVE_TESTS` | `1` runs tests that hit real exchange APIs |

## Market data (crypto)

Open **Data sources** in the UI: check a venue's reachability from your network, then sync
its instrument list. On an instrument page, **Fetch latest** downloads closed 1h/4h/1d bars
(about 1000 bars the first time, then only new bars). Data comes from public, keyless exchange
endpoints via [CCXT](https://github.com/ccxt/ccxt). Each exchange's terms of use apply.

## Iranian markets (TSE, IFB)

Sync **TSE** and **IFB** on the Data sources page. This loads stocks, base-market stocks,
rights and ETFs from TSETMC, plus the Tehran trading calendar (the days TEDPIX traded). Each
instrument page offers daily bars (full history), adjusted or unadjusted prices, rial or toman
display, Solar Hijri dates and Codal disclosures.

- Prices are stored as published, in **IRR**. Toman (IRR ÷ 10) is a display option only.
- Candle close = last trade price. TSETMC's official closing price is kept separately because
  the base-volume rule can push it outside the day's high/low.
- Adjusted prices are computed on request from the exchange reference price
  (`priceYesterday`) versus the previous official close. Each adjustment is matched against
  TSETMC's adjustment and share-change records. Moves across sessions missing from the data
  are reported but **not** applied.

## International markets, metals and FX

- **Yahoo Finance** (unofficial, keyless, personal use) provides stocks, ETFs, FX majors, COMEX
  gold/silver futures (continuous front-month, not roll-adjusted) and indices, with 1h (about
  2 years) and 1d bars. Sync loads a default list. Add any supported symbol on the Data sources
  page (e.g. `MSFT`, `VOO`, `GBPUSD=X`, `SI=F`). Yahoo prices are split-adjusted; "Adjusted"
  also applies dividends (equities and ETFs only).
- **TGJU** (unofficial aggregator) provides the Tehran free-market USD/IRR and EUR/IRR, the
  Emami coin, 18k gold per gram, and a global gold-ounce reference. These are **reference
  quotes**, not executable venue prices.
- Spot XAU/USD from an official API needs a key (Twelve Data, planned when you provide one).

## Technical analysis

Each instrument page shows a deterministic technical analysis (no LLM). Conclusions come first
(data quality, trend and momentum, regime, structure, zones); patterns, setups, the event study
and the indicator library open on demand. The chart can overlay SMA 20/50/200, Bollinger bands,
S/R lines, breakout markers and an RSI pane. Relative strength uses a benchmark: BTC for
crypto, SPY for US stocks and ETFs. API: `GET /api/instruments/{id}/analysis/technical` and
`/analysis/mtf`.

At a glance, every report carries:
- a data-quality state, market rules and its methodology (calculation version, config hash);
- indicators by family, structure, zones, regime and the multi-timeframe matrix;
- volume flow, VWAP, an *estimated* volume profile and tradability;
- patterns, gaps, Fibonacci, divergence, Elliott *candidates*, cycles and relative strength;
- setups with their event-study validation, and family-group confluence.

Modules that cannot be computed say so: `unavailable`, `insufficient` or `not_applicable`,
with a reason. Order flow and breadth are always unavailable with current sources.

Reports are cached in memory for 10 minutes per identical input: the same bars, benchmark
bars, instrument metadata, config hash and day. A new bar or a config change recomputes the
report.

The technical analyst's evidence pack is bounded to about 14,000 characters:
- lower-priority items (secondary timeframes first) are dropped and listed as omitted;
- essentials (data quality, close, trend, event study, setups) always stay.

Output checks reject:
- calling anything an "edge" unless a signal family is *demonstrated* in the evidence;
- entries built on a live setup that do not state its validation label.

Conventions: EMA seeded with an SMA; RSI/ATR/ADX use Wilder smoothing; Bollinger uses population
standard deviation. Indicators run over the full stored history, on adjusted prices where
available, and never interpolate gaps. Volatility is annualized from the market's schedule.

**Data quality.** Every series gets one state, with the issues behind it:
- **invalid**: broken ordering or OHLC;
- **insufficient**: fewer than 30 bars;
- **degraded**: stale data, missing bars or uncertain corporate actions in the last 250 bars,
  recent price spikes or repeated identical bars, many single-price bars, unadjusted jumps;
- **valid**: none of these.

Older issues are listed as notes. The risk gate vetoes invalid or insufficient data and warns on
degraded data.

**Weekly and monthly** trends are built from stored daily bars, using **completed periods
only**. Weeks are Mon-Sun, or Sat-Fri for Tehran.

**Indicator library** (about 60 values, fewer without volume, grouped into families).
Indicators in one family are never counted as independent confirmations:
- moving averages: WMA, HMA, DEMA, TEMA, VWMA, KAMA, ALMA, slopes;
- trend strength: Aroon, efficiency ratio, regression;
- trailing lines: Supertrend, Parabolic SAR;
- channels: Ichimoku, Donchian, Keltner;
- oscillators: Stochastic, StochRSI, Williams %R, Ultimate, CCI, Fisher;
- momentum: PPO, TSI, TRIX, DPO, RVI, Awesome;
- volatility: Parkinson, Garman-Klass, Rogers-Satchell, Yang-Zhang, downside, gap, jumps;
- volume flow: see **Volume** below.

Formulas are checked by hand and against the `ta` library. Parabolic SAR follows Wilder: the
SAR is clamped to the prior two bars before testing for a reversal.

**Structure.** A swing is the extreme of 2k+1 bars, confirmed only k bars later; until then it
is reported as *provisional*. HH/HL/LH/LL labels and BOS/CHOCH breaks use only swings confirmed
before the breaking bar.

**Zones.** Support and resistance zones merge levels from five families:
- swings;
- prior week/month (or day) highs/lows, with floor pivots;
- 365-day and stored-history extremes;
- SMA50/200;
- volume-based levels (anchored VWAPs, estimated profile levels). Each zone reports:
- touches, mean reaction (ATR), breaks and retests held/failed;
- the number of independent families;
- an invalidation level.

**Regime.** Rule labels for trend strength, volatility (compression/expansion), serial
dependence, noise, liquidity and transitions. Thresholds are configurable; the labels are not
probabilities.

**MTF.** The `/analysis/mtf` endpoint returns this per timeframe, plus the dominant direction,
countertrend timeframes and structure conflicts.

**Volume.**
- Volume flow (one family): OBV, A/D, CMF, Chaikin, MFI, Force, EoM, VPT, PVI/NVI, volume
  oscillator, up-volume share. Missing volume is never treated as zero.
- VWAP (week/month to date, session, anchored at the last confirmed swings and structure
  break), with volume-weighted ±1/2 sd bands and close-based reclaim/loss/rejection. For TSE it
  uses the exchange-reported traded value / volume; elsewhere it uses the typical price, which
  is labelled as an approximation.
- A volume profile (POC, value area, HVN/LVN, acceptance), **estimated** by spreading each
  bar's volume over its range; it is not exchange volume-at-price.
- Anchored VWAPs and profile levels also feed the S/R zones as one "volume-based" family.

**Tradability.** Measured from the bars:
- traded value and its trend; Amihud illiquidity;
- capacity at 10% participation;
- gap frequency; price-limit locks; missing sessions.

`?notional=` on `/analysis/technical` checks a position size against traded value.

Spread, depth, market impact and all **order-flow** analysis are reported as **unavailable**:
no current source provides quotes, an order book or trades. FX and TGJU have no volume, so
their VWAP, profile and volume flow are unavailable too.

**Patterns and price behaviour.** All are deterministic rules with a status and an invalidation
level. None is treated as predictive: pattern names are not validated, only the signal
families in **Setups and validation** below are evaluated.
- **Candlesticks** (32 patterns): geometry thresholds and prior-trend context from bars before
  the pattern. Limit-locked bars never form a pattern. A pattern is confirmed by a close beyond
  its extreme within 3 bars; otherwise it fails or expires.
- **Chart patterns** come only from confirmed swings, so detection never uses unseen bars. They
  cover double/triple tops and bottoms, (inverse) head and shoulders, triangles, wedges,
  rectangles, channels, broadening, diamond, flags and pennants, (inverse) cup and handle,
  rounding tops and bottoms, ABCD, Gartley/Bat/Butterfly/Crab and an approximate Wolfe wave.
  Overlapping alternatives are kept.
- **Gaps:** size in ATR; full or partial; fill, hold or quick failure; weekend, holiday or
  suspension context. The breakaway, continuation and exhaustion types are labelled as
  hypotheses.
- **Fibonacci:** retracements, extensions and ABC projections on the last, previous and major
  confirmed legs. Only levels that coincide with an S/R zone are highlighted.
- **Divergence:** regular and hidden, on explicit confirmed pivot pairs for RSI, Stochastic,
  MACD, OBV, MFI and the benchmark ratio. It is dated when the second pivot is confirmed.
  Indicators that agree are grouped, and their independent families are counted. Breadth
  divergence is unavailable.

**Elliott Wave** (optional, `elliott_enabled`): *candidate* counts from confirmed swings at
several degrees (the pivot window × 1, 2 and 4).
- Shapes: impulses, diagonals, wave 5 in progress, zigzags, flats (regular, expanded, running),
  contracting triangles and W-X-Y combinations.
- Hard rules are enforced: wave 2 stays beyond the start of wave 1, wave 3 is never the
  shortest, and wave 4 never overlaps wave 1 except in diagonals. Counts that fail any hard
  rule are never shown.
- Guidelines (alternation, extensions, typical retracements, channel) are measured and listed,
  not required.
- Each count has its swing points with timestamps, measured Fibonacci ratios, a status and an
  invalidation level; nesting across degrees is listed.
- The app never presents a single definitive count. Elliott features are not validated and do
  not drive decisions.

**Cycles and seasonality:**
- return autocorrelation with Ljung-Box;
- the periodogram's dominant period with Fisher's g test, called *stable* only if both halves
  agree;
- weekday, month and hour effects that must pass a Bonferroni-corrected, step-wise test and keep
  their sign in the second half;
- the post-closure effect;
- swing and trend durations.

**Relative strength:**
- the ratio line, relative momentum and leader/laggard label;
- beta and downside beta, the volatility ratio and correlation change;
- benchmark confirmation.

Sector/peer comparisons and market breadth are unavailable.

**Setups and validation.** Eight signal families, each long and short: breakout, retest, mean
reversion, trend pullback, new 252-bar extreme, relative-strength leadership, level reclaim
(failed breakdown) and volatility expansion. Signals use bars up to each close only; a
look-ahead check recomputes them on a truncated history and must match.
- **Event study** per family and direction on the instrument's own history:
  - entry at the next open; skipped if the open gaps more than 0.5 ATR, or on a locked session;
  - exit at the close 20 bars later; trades never overlap;
  - costs from the venue preset (including sales tax and perpetual funding).
- **Statistics:**
  - Welch test against unconditional entries, Holm-adjusted across the tests run;
  - bootstrap CI of the net return, Wilson CI of the win rate, MFE/MAE in ATR;
  - stability across 4 consecutive time blocks;
  - results by trend regime.
- **Labels:**
  - *demonstrated*: at least 30 events, Holm p < 0.05, a positive net return and stable
    blocks;
  - *weak*: unadjusted p < 0.10;
  - *none* (no effect found) or *insufficient* (fewer than 10 events, not tested).
  - Shorts are *not applicable* where short selling is not allowed. Reference quotes (TGJU)
    are not evaluated.
- **Candidate setups:** a family that fired in the last 3 bars, with:
  - entry reference and maximum deviation;
  - structural invalidation, ATR levels, targets from zones and reward-to-risk after costs;
  - horizon and expiry;
  - supporting and contradicting families, liquidity/gap/limit exposure and its family's
    validation label.
  - No fill or position size is assumed; the risk engine decides.
- **Confluence:** one vote per group of related indicator families (trend, momentum,
  participation, structure, relative). This measures agreement, not probability, and it is
  not validated.
- **Survivorship:** results describe one surviving instrument. Delisted instruments are not in
  the database.

Thresholds can be overridden with `FORSYN_TECHNICAL_CONFIG`: pivots, levels, breakouts,
ADX/RSI labels, quality checks, pattern tolerances, Elliott degrees, and setup and validation
parameters. Every report carries a calculation version and a config hash. Setup and validation
parameters are fixed in advance and never fitted to the data being evaluated.

## Quantitative analysis and backtesting

- Each instrument page shows historical risk/return for buy-and-hold: annualized return,
  volatility, Sharpe with a 95% interval, max drawdown, VaR/ES (95/99%), skew/kurtosis, and
  beta vs benchmark. `POST /api/analysis/correlation` gives a correlation matrix.
- **Backtest** page (`/instruments/{id}/backtest`): buy-and-hold, SMA cross, Donchian breakout
  and RSI mean reversion. A signal at bar t's close executes at bar t+1's open. Fees, spread,
  slippage, sell-side tax and funding are **editable assumptions** (per-venue presets). Short
  selling and fills on limit-locked TSE sessions follow instrument rules. Results include
  bootstrap and Sharpe confidence intervals, walk-forward out-of-sample tests, regime breakdowns
  and warnings. Every run is stored with its inputs, data range and code version.
- Backtests describe the past under stated assumptions. They are not forecasts.

## Derivatives inputs (options and rates)

The quantitative engine is being extended to derivatives in milestones (see
[PROJECT_STATUS.md](PROJECT_STATUS.md)). Q-1 added the inputs, Q-2 the pricing core, Q-3
volatility analytics, Q-4 alternative pricing models, Q-5 option strategies, Q-6 volatility
forecasting and perpetual funding, Q-7 portfolio construction and risk, Q-8 statistics and
experiment tracking. The final feature matrix is in PROJECT_STATUS.md.

- **TSE/IFB options:** `POST /api/derivatives/tse/sync` stores option contracts from TSETMC's
  option market watch. Each is linked to its underlying by the exchange's instrument code,
  with strike, expiry, contract size and call/put taken from the feed's fields. The Persian
  contract name is used only as a cross-check; a contract whose name disagrees is skipped.
  - Every sync also stores one quote snapshot per contract (bid/ask with sizes, last, close,
    volume, open interest, underlying price) with quote checks: missing sides, crossed or
    locked, wide spread, minimum-price quotes, no trade, above the theoretical upper bound,
    expired and outside the session.
  - `GET /api/instruments/{id}/options?as_of=...` returns the chain with the latest snapshot
    taken at or before `as_of`, so past analyses never see later quotes. The midpoint is not
    an executable price.
  - Exercise style is recorded as European from a secondary source (unverified); settlement
    is unknown. Underlyings must be synced first.
- **Rates:** `POST /api/rates/sync` builds:
  - `IRR-TBILL`: zero rates implied by treasury bills (اخزا), market-implied;
  - `USD-CMT`: FRED constant-maturity yields, a labelled proxy.
  - `GET /api/rates/{ccy}?on=` returns the latest curve on or before a date (interpolated in
    log discount factor, flagged when extrapolated).
  - A user override (`PUT /api/rates/{ccy}/user`) is stored as an assumption and used only
    when explicitly requested; it never replaces a market curve silently.

**Pricing (Q-2).**
- **Black-Scholes-Merton** for European options with a continuous dividend yield.
  - Outputs: price, intrinsic and time value, no-arbitrage bounds.
  - Expiry and zero volatility are handled as explicit cases, never with NaN or inf.
- **Greeks:** 16 analytic Greeks (delta through vera), each checked against finite
  differences in the tests.
  - Units: vega per 1.00 vol, plus `vega_pct` per vol point; theta = -dV/dT per year, plus
    `theta_day` per calendar day.
- **Implied volatility:** Brent's method within a bracket, after a bounds check.
  - Prices below the lower bound, at the upper bound, or with no time value return a status
    and no IV.
  - Every solve reports iterations, the residual and plausibility flags.
- **Model selection** is contract-aware and deterministic:
  - BSM for European contracts;
  - unavailable for American contracts that may be exercised early, for futures underlyings
    (Black-76, Q-4) and for unknown exercise styles.
  - Unverified terms, unknown settlement, a dividend assumption or a proxy rate cap the
    status at `indicative`.
- **Valuation endpoint:** `GET /api/instruments/{id}/options/valuation?as_of=`.
  - For an underlying: the chain with bid/ask/mid IVs, Greeks per contract, parity checks
    and ATM IV by expiry.
  - For an option: one full valuation (`sigma` overrides the midpoint IV).
  - `POST /api/derivatives/bsm` is a calculator on caller-supplied inputs.
- **Parity check:** put-call parity is tested against the quoted bid/ask range, widened by
  the underlying's trading cost. A discrepancy is reported as such, not as an arbitrage.
- **Quant analyst:** gets a one-line options summary (counts, ATM midpoint IV by expiry,
  parity result and caveats), never the chain.

**Volatility (Q-3).** The instrument page of a TSE/IFB underlying has an **Options and
volatility** panel. Its buttons, "Sync option quotes" and "Load IV history", fetch from TSETMC.
- **Per expiry:**
  - number of strikes passing the quote-quality rule: both bid and ask give an IV, and they
    are within 25 vol points;
  - ATM IV, interpolated at forward moneyness 0;
  - realized volatility over a window matched to the expiry (close-to-close, Parkinson,
    Yang-Zhang);
  - IV minus realized, skew slope dIV/dk, and the 25-delta risk reversal / butterfly when both
    wings exist.
- **SVI fit:**
  - status `fitted` (RMSE at most 5 vol points, no butterfly arbitrage);
  - `rejected` (kept only for diagnosis);
  - `not_fitted` (fewer than 5 strikes on both sides of the forward).
  - Quotes are never replaced by fitted values.
- **Term structure:** shape, slope and whether ATM total variance increases with maturity
  (the calendar check). Small charts show the smile and the term structure.
- **IV history (close-based):**
  - each day an option traded, its last trade against the underlying's last trade that day;
  - that day's IRR-TBILL curve, rebuilt from treasury-bill closes (at most 7 days old);
  - days before the underlying's last price adjustment are excluded (strikes are adjusted at
    corporate actions).
  - IV rank = (current − min) / (max − min); IV percentile = share of earlier days below
    current. The two are distinct.
- **API:** `GET /api/instruments/{id}/options/volatility?as_of=`,
  `POST /api/instruments/{id}/options/history` (about one second per contract).

**Pricing models (Q-4).** Valuation uses the model that fits the contract:
- European on a spot underlying: BSM;
- European on a futures price: Black-76;
- American: a CRR lattice with early exercise (its IV inverts the lattice);
- unknown exercise style: no value.

Every TSE contract is valued as European, because the exercise style comes from an unverified
secondary source. The chain therefore also shows **"if American"**: the extra value an
American contract would have at the same volatility.

Calculators on caller-supplied inputs:
- `POST /api/derivatives/black76`;
- `POST /api/derivatives/lattice`: CRR or trinomial, American or European, known cash
  dividends (escrowed model). It returns the early-exercise boundary, Greeks and three error
  estimates: European lattice vs BSM, change from steps/2, and the control-variate price.
- `POST /api/derivatives/montecarlo`:
  - seeded GBM; European, Asian or barrier payoffs (the last two are research only);
  - antithetic and control variates;
  - standard error, 95% CI and the measured variance-reduction factor.

**Option strategies (Q-5).** Below the options panel, **Option strategies** builds a template on
the listed contracts.
- **Templates:**
  - single calls and puts;
  - covered call, protective put;
  - the four verticals;
  - straddle, strangle, call butterfly, iron condor;
  - call and put calendars.
  - Any template can be reversed (short).
- **Defaults:** the nearest expiry and the strikes around the spot.
- **Entry prices:** executable by default (buy at the ask, sell at the bid). A missing side makes
  the strategy `unavailable`; the midpoint is used only when chosen, and labelled
  `indicative`.
- **Results:**
  - net premium and maximum profit/loss (or unbounded);
  - breakevens (exact for one expiry; model-dependent for calendars);
  - a P&L chart at expiry and today;
  - position Greeks in rials;
  - a scenario grid of spot shocks x volatility shifts x days, fully repriced with each leg's
    own model and midpoint IV.
- **TSE checks:**
  - whole contracts, and size against the best-level quantity;
  - no short stock;
  - today's price band from TSETMC: entry prices within the band, and the sessions a scenario
    move needs.
- **Not modelled:** option commissions (none unless you give `option_fee_bps`), margin, and
  exit/exercise costs.
- **API:**
  - `GET /api/strategies/templates`;
  - `POST /api/instruments/{id}/strategies` (a template or explicit legs);
  - `POST /api/strategies/analyze` (a calculator on your own prices and volatilities).

**Volatility models (Q-6).** On any instrument with daily bars, **Volatility models** ->
"Compare models" runs EWMA, GARCH(1,1), GJR-GARCH, EGARCH and HAR (via `arch`). It takes a few
seconds.
- **Test:** one-step forecasts over the last 500 daily returns, refit every 21. Scored with
  QLIKE and MSE against squared returns.
- **Choice:** a model replaces EWMA only if a Diebold-Mariano test says it is significantly
  better (p < 0.05).
- **Output:**
  - a forecast term structure;
  - for TSE underlyings with options, ATM IV vs the forecast for each expiry (descriptive).
- **TSE/IFB data checks:**
  - returns beyond any daily price band (|log return| > 20%) are excluded as data breaks
    (unadjusted corporate actions), and listed;
  - the share of limit-locked sessions is reported, since it understates variance.
- **API:** `GET /api/instruments/{id}/analysis/volatility-forecast`.

**Perpetual funding (Q-6).** KuCoin perpetuals have a **Perpetual funding and basis** panel.
"Sync from KuCoin" stores:
- settled funding history (365 days);
- a mark/index/open-interest snapshot (open-interest history only builds up from these);
- daily bars of the perpetual and its spot pair.

The panel shows:
- what a long paid over 7/30/90/365 days, and annualized;
- the share of positive settlements and a funding chart;
- mark vs index and daily basis vs spot.

Backtests of a perpetual use the stored funding history on the bars it covers instead of the
constant assumption (`funding_source`: `auto` or `constant`).

API: `POST /api/instruments/{id}/perpetual/sync`, `GET /api/instruments/{id}/perpetual`.

**Portfolio (Q-7).** The **Portfolio** page has two parts.
- **Construct a portfolio:** pick 2-30 instruments and a base currency (USD, EUR or IRR).
  - **Inputs:** returns are computed per asset on its own bars and converted at the last FX
    fixing (EUR/USD; USD/IRR is a TGJU reference rate; USDT = USD). TSE data breaks are
    excluded. Weekly returns are used when calendars differ.
  - **Methods:** equal weight, inverse volatility, minimum variance, risk parity and
    mean-variance, on a Ledoit-Wolf covariance. Mean-variance runs only with your risk
    aversion; none is assumed.
  - **Comparison:** all methods are compared out of sample with drift and venue costs.
  - **Risk:** historical, parametric and filtered-historical VaR/ES with Kupiec and
    Christoffersen backtests, worst windows and named episodes.
- **Holdings risk:** your positions (options included) plus open paper positions.
  - **Valuation:** value, delta exposure and concentration by underlying.
  - **Risk:** VaR/ES by historical full repricing (options repriced with their own model and
    IV), named episodes, and your own shocks (per instrument, option volatility, FX).
- **Risk page (optional limits):** maximum portfolio VaR, maximum ES and maximum single-name
  share. When set, the trade-plan risk gate checks the paper book plus the new plan against
  them; a portfolio it cannot measure is then vetoed.
- **API:** `POST /api/portfolio/construct`, `POST /api/portfolio/holdings`.

**Statistics and experiments (Q-8).**
- **Time-series statistics** (instrument page, "Run diagnostics"):
  - ADF and KPSS stationarity of log price and returns, read jointly;
  - CUSUM stability of the mean, and variance regimes (binary segmentation, LWZ penalty);
  - an ARIMA baseline against a random walk out of sample (R2, Diebold-Mariano, direction
    hit rate), gross of trading costs.
- **Cointegration** (Portfolio page, "Test cointegration"):
  - Engle-Granger for every pair and Johansen for the basket, with Bonferroni and
    Benjamini-Hochberg adjustment;
  - half-life, current z-score, and a hold-out test of the hedge ratio;
  - a pair is "credible" only when it survives both the adjustment and the hold-out.
- **Experiments page:** time-series, volatility-model, portfolio and cointegration runs are
  stored with their inputs, data range, code version and results; backtests are listed too.
  "Re-run" repeats a run on the same data range and reports whether the numbers reproduced, the
  data changed or the code changed.
- **API:** `POST /api/experiments` (kind `timeseries`, `volforecast`, `portfolio`,
  `cointegration`), `GET /api/experiments`, `GET /api/experiments/{id}`,
  `POST /api/experiments/{id}/rerun`.
- **Quant analyst:** gets a time-series line and, when paper positions are open, a paper-book
  risk line.

## AI providers (LLM infrastructure)

Free tiers only; the analytics never depend on them. Add one or more keys to `.env` (see
`.env.example`), restart the backend, then open **AI providers**. There you can check each
provider's reachability and confirmed models, run a self-test, and inspect the failover log.

- **Routing:** each task picks the best eligible model (configured, reachable, model confirmed
  by the provider's live list, circuit closed, within RPM/RPD budgets, big enough context), then
  falls back in quality order. Strong tasks may fall back to fast models; fast tasks never
  escalate.
- **Retries:** bounded per model, exponential backoff with jitter, `Retry-After` honoured (up
  to 20 s), and global caps of 8 attempts and 180 s.
- **Circuit breakers:** auth/forbidden errors pause a model until re-checked; repeated transient
  failures pause it with growing cooldowns.
- **Structured output:** JSON validated with Pydantic, one repair round, then the next model.
- **Paid models (opt-in only):** Z.ai's larger GLM models, DeepSeek and Kimi are supported.
  They need both `FORSYN_LLM_FREE_ONLY=false` and the provider listed in
  `FORSYN_LLM_PAID_PROVIDERS`, with a per-provider daily token cap. Free models are tried
  first unless `FORSYN_LLM_PREFER_FREE=false`.
- **Custom providers:** any OpenAI-compatible API via `FORSYN_LLM_CUSTOM_PROVIDERS` (JSON). Its
  models count as paid unless declared free. Invalid entries are ignored and shown on the AI
  providers page.
- **Durable workflows:** task state lives in the database. If no provider is available, the
  task is marked failed and the run *incomplete*, never fabricated. **Resume** re-runs only
  unfinished steps, and runs interrupted by a restart become resumable.

### Choosing models per role

**Models** (next to "Run AI analysts") picks a model for each analyst (technical, quantitative,
fundamental) and for the investment board, e.g. technical on GLM, quant on gpt-oss, fundamental
on Llama, board on gpt-oss. The defaults are also editable on the AI providers page.

- A chosen model is tried first. If it is unavailable, rate-limited beyond one retry, or its
  output fails validation, the usual best-available chain answers. Each report shows the model
  that actually answered and says when it fell back.
- "Auto" keeps best-available routing. Paid models can only be chosen when the cost policy
  allows them.
- A different choice is a different run. Cached reports are reused only if the chosen model
  wrote them.

## AI analysts (specialist agents)

On an instrument page, **Run AI analysts** starts three independent analysts (technical,
quantitative, fundamental). Each one:
- receives only its own **evidence pack** computed by code: indicators, levels, ATR reference
  levels, setups with their validation, risk statistics, backtests with walk-forward results,
  corporate actions, Codal filings and real (USD) returns. The technical pack is bounded to
  about 14,000 characters, and anything left out is listed as omitted;
- must cite evidence ids for every claim. Deterministic guards reject reports that cite
  non-existent evidence, use numbers that don't appear in the evidence, mention timeframes
  without data, or place stops/targets on the wrong side of their stated bias. The technical
  analyst also may not call anything an "edge" unless the event study labels a signal family
  *demonstrated*, and an entry built on a live setup must state that setup's validation
  label. A rejected report gets one repair round, then the next model;
- records the exact evidence, prompt version and model used. Identical inputs reuse the stored
  report.

If no provider produces a valid report, that analyst is marked **incomplete**. The reason is
stored and nothing is guessed. Reports are AI interpretations of calculated evidence, not
investment advice.

### Forecast analyst (Kronos, runs locally)

A 4th, optional analyst uses [Kronos](https://github.com/shiyu-coder/Kronos) (MIT), an open-source
foundation model for candlestick data, run **on your PC's CPU** (Kronos-small, 24.7M parameters).
For every instrument it computes:
- **the forecast**: 30 sampled paths of the next 5 and 10 sessions (median, 10-90% range, share of
  paths up), and a **plausibility check** against the instrument's own historical range of moves;
- **its own track record**: walk-forward forecasts from 20 past dates (each using only data up to
  that date), scored on direction (with a confidence interval), error versus a "no change"
  forecast, and whether its 10-90% band really holds ~80% of outcomes.

The app labels reliability as demonstrated, weak or none. The forecast analyst (an LLM, choosable
in **Models**) may not rate the forecast above that label, and its confidence is capped when no
skill is shown. Results are cached per latest bar; one instrument takes about 2-3 minutes.

Setup: only PyTorch is needed (CPU build, from the PyTorch index):

```powershell
backend\.venv\Scripts\python -m pip install --no-deps --index-url https://download.pytorch.org/whl/cpu torch jinja2
```

The weights (~115 MB) download once from Hugging Face at pinned revisions, verified by SHA-256,
into `backend/.cache/kronos`. Without PyTorch, the forecast analyst is shown as **skipped** and
everything else works. `FORSYN_FORECAST_ENABLED=false` turns it off.

## Investment board

When all three analyst reports are complete, **Convene board** runs a bounded, adversarial review:
1. A bull advocate and a bear advocate each build the strongest *evidence-based* case. They
   work independently and neither sees the other's case.
2. A reviewer lists contradictions, weak assumptions and missing evidence, and asks the
   analysts at most 3 targeted questions. Each question is answered by that analyst from its
   own evidence pack.
3. Each side gets one rebuttal.
4. A chair decides: BUY / LONG CANDIDATE, SELL / SHORT CANDIDATE, WAIT, NO TRADE or ANALYSIS
   INCOMPLETE.

Deterministic guards enforce the rules:
- Every argument must cite source evidence (T\*/Q\*/F\*); an analyst's opinion alone doesn't
  count.
- Numbers must appear in the evidence.
- A long or short decision needs an analyst with that bias, and a short needs short selling to
  be available.
- When the analysts disagree, the disagreement must be recorded; consensus is never forced.
- Board confidence can't exceed the most confident analyst: agreement between models is not
  extra evidence.

Identical analyst reports reuse the previous board. If models are unavailable, the board stays
incomplete and resumable, and no decision is made.

## Trade plans and the risk gate

Set your limits on the **Risk** page. Nothing is pre-filled, and until the limits are set the
gate vetoes every plan. The limits are:
- paper capital per quote currency;
- risk per trade, max position, total exposure and leverage;
- minimum reward-to-risk after costs;
- liquidity cap;
- optional entry-validity and max-holding sessions.

On an instrument page, **Build trade plan** turns the latest board decision into a deterministic
conditional plan (no AI involved):
- entry zone, stop and targets from computed support/resistance or ATR (each labelled);
- reward-to-risk before and after costs;
- a position size bounded by your limits;
- cancellation rules, recent filings and limitations;
- read-only technical setup context for the decided direction: live setups and each signal
  family's event-study label. It changes no level, size or check.

WAIT / NO TRADE produce no plan. An **independent risk gate** re-reads the latest data,
recomputes risk and reward-to-risk itself, and can veto any plan. It checks:
- settings, data freshness, and whether the decision and plan are current;
- executable prices, TSETMC limit-queue sessions and short availability;
- stop validity, target direction and reward-to-risk;
- risk per trade, position size, leverage, exposure and liquidity.

Nothing is sent to a broker. An approved plan can be paper-traded (below); live trading is
not implemented.

## Paper trading and monitoring

An approved plan can be opened as a **paper position** (simulated; nothing is sent to a broker).
The risk gate re-checks it at that moment, including the exposure of existing paper positions.
Positions are simulated on new daily bars, conservatively:
- limit fills in the entry zone, or at the open when a bar gaps through it;
- no fills or exits on sessions locked at one price (TSE limit queues);
- the stop is assumed to hit before the target within the same bar;
- the whole position exits at the first target;
- entry expiry, cancel-if-closed-beyond-stop and time exits from your settings;
- P&L net of the venue cost assumptions, with R-multiples against the planned risk.

The **Paper** page shows positions and per-currency performance. The **Monitor** page shows
alerts (fills, stops, targets, expiries, stale data, failed refreshes, incomplete workflow
runs), workflow status and AI-provider error rates. A background monitor refreshes daily bars
for active positions every `FORSYN_PAPER_MONITOR_MINUTES` (default 60), and **Update now**
runs it on demand.

## Data integrity rules

No fabricated market data. All data is labeled with its source and retrieval time, and
delayed, cached, simulated and missing data are labeled as such. Synthetic data appears only in
labeled tests.
