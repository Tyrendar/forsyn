# Project status

_Last updated: 2026-10-25 · All 12 milestones done; technical analyst upgrade (TA-1 to TA-7) done._

## Confirmed requirements (from discovery, 2026-10-17)

- Scope: research, backtesting, paper trading. **No live execution** without separate approval.
- First market: crypto (spot + perpetuals), then Iranian equities (M3), then other markets (M4).
- Horizon: swing (days–weeks) → 1D / 4h / 1h bars.
- Runtime: local Windows PC behind VPN/proxy → per-adapter proxy + reachability checks.
- Single user, loopback-only, no auth. English UI; RTL + Persian search on Iranian pages.
- Database: PostgreSQL via Docker Desktop.
- LLMs: free-tier only; best model per task with ordered fallback chain; app works with no LLM.
- API keys: none yet; request specific free keys per milestone.
- Risk limits configurable; **no built-in defaults**, so the risk gate rejects every trade until configured.

## Milestones

| # | Milestone | Status |
|---|---|---|
| 1 | Foundation | ✅ done |
| 2 | Market data: crypto via CCXT, bars, freshness, charts | ✅ done |
| 3 | Iranian markets: TSETMC, Codal | ✅ done |
| 4 | Other adapters: intl equities, gold, forex | ✅ done |
| 5 | Technical analysis | ✅ done |
| 6 | Quant engine and backtesting | ✅ done |
| 7 | LLM infrastructure | ✅ done |
| 8 | Specialist agents | ✅ done |
| 9 | Investment board | ✅ done |
| 10 | Trade planning and risk gate | ✅ done |
| 11 | Paper trading and monitoring | ✅ done |
| 12 | Hardening | ✅ done |

## Milestone 1: Foundation

**Built**
- Backend (`backend/app`): settings via pydantic-settings (`SecretStr` DB URL), JSON logging with
  secret redaction, SQLAlchemy 2 models `Venue` and `Instrument`, Alembic migration `0001`.
- API: `GET /api/health` (returns 503 with `degraded` when the DB is down),
  any DB outage on other endpoints → 503 `Database unavailable`, `GET /api/venues`, `GET /api/instruments` (search over symbol, name and Persian name; filters for
  asset class, venue and active; pagination), `GET /api/instruments/{id}`.
- Frontend: React shell with routing, a health indicator (ok / degraded / unreachable), a
  dashboard, and an instrument search page with RTL Persian names. Vite proxies `/api`.
- `docker-compose.yml` (Postgres 17 on loopback), `.env.example`, `.gitignore`, README.

**Tests (executed 2026-10-17)**
- Backend: `pytest` → 18 passed (migrations up/down, instrument identity uniqueness, search
  including Persian, filters, validation, health degraded path, DB-outage 503, log/secret redaction). `ruff` clean.
  Also passed against PostgreSQL 17 (Docker) on 2026-10-17.
- Frontend: `vitest` → 7 passed; `tsc -b` clean; `vite build` succeeds.
- Manual run (no DB): API starts; `/api/health` → 503 degraded; other endpoints → 503
  "Database unavailable"; UI shows the degraded status and the error message; logs are JSON with
  no secrets.

**Decisions**
- pytest uses a project-local `--basetemp=.pytest_tmp` (Windows can't clean the default temp dir).
- Instrument identity = `(venue, external_id)` (provider's stable ID), never the ticker alone.
- Enums are stored as VARCHAR + CHECK (`native_enum=False`) so they're cheap to extend and portable.
- Synchronous SQLAlchemy + psycopg 3; async only if profiling justifies it.
- Tests run the real Alembic migrations on throwaway SQLite; `TEST_DATABASE_URL` enables Postgres.
- Small shadcn-style components are hand-written (`components.json` is present for the shadcn CLI later).
- Toolchain versions installed: FastAPI 0.143, SQLAlchemy 2.1, Alembic 1.20, React 19.3,
  React Router 8, Vite 8, Vitest 5, TypeScript 7, Tailwind 4.

**Limitations / open items**
- Persian search does not yet normalize Arabic/Persian letter variants (ي/ی, ك/ک) or digits. Planned for M3.

## Milestone 2: Market data (crypto)

**Reachability probe (2026-10-17, dev machine, no VPN):** KuCoin spot and futures, Bitget and Gate
were reachable. Kraken, OKX, Bybit, Binance and Coinbase were blocked (403 or network error).
KuCoin is the default (`kucoin` spot, `kucoin-futures` perpetuals). Bitget and Gate are registered
but disabled.

**Built**
- `app/marketdata/`: provider-neutral types and adapter protocol, a CCXT adapter (public endpoints,
  shared rate limiter per venue, optional http/socks proxy, error classification
  `unreachable | rate_limited | bad_request | provider_error`), a venue registry, deterministic
  quality checks and an ingestion service.
- Storage (migration `0002`): `bars` with PK `(instrument, timeframe, ts)` and idempotent upsert;
  `source` and `retrieved_at` are kept per bar and NULL volume means "not provided".
  `data_fetches` logs every fetch attempt (status, counts, error).
- Rules: only **closed** candles are stored (the forming candle is dropped, so no look-ahead).
  Invalid OHLC, non-positive prices, misaligned timestamps and duplicates are rejected and
  reported. Gaps are reported, never filled. Freshness is `fresh | stale (N bars behind) | missing`.
- Fetching: the first fetch backfills 1000 bars, after that only new bars are fetched (at most
  5000 per call). Failures keep already-stored bars and report `partial` or `error` (HTTP 502).
- API: `GET /api/marketdata/venues`, `POST /api/marketdata/venues/{code}/check` (one real request),
  `POST …/{code}/sync` (create, update, deactivate delisted), `POST /api/instruments/{id}/bars/refresh`,
  `GET /api/instruments/{id}/bars` (bars plus sources, freshness, gaps, last fetch status).
- UI: Data sources page (reachability check, sync) and an instrument page with a Lightweight
  Charts v5 candles + volume chart, 1h/4h/1d tabs, "Fetch latest", and freshness/source/gap/error
  labels. The chart page is code-split and wrapped in an error boundary.

**Tests (executed 2026-10-17)**
- Backend: 33 passed, 1 skipped (the live test). Covers quality rules, incremental
  ingestion and idempotency, partial failure, sync and delisting, CCXT mapping, error
  classification, proxy configuration, and the API. Live test `FORSYN_LIVE_TESTS=1` against KuCoin:
  passed. `ruff` clean. Same results on **SQLite and PostgreSQL 17**.
- Frontend: 12 passed; `tsc -b` clean; `vite build` OK.
- End-to-end on PostgreSQL (real `.env` config): migrations 0001→0002 applied; health ok; both
  KuCoin venues reachable (2.5–3.3 s); 968 spot + 701 perpetual instruments synced, re-sync
  changes nothing; BTC/USDT 1d/4h/1h 1000 closed bars each, timestamps stored tz-aware, repeat
  refresh stores 0; chart renders.
- Earlier end-to-end on scratch SQLite: both venues reachable (~4–5 s); synced
  968 spot and 701 perpetual instruments; BTC/USDT 1d and BTC/USDT:USDT 4h/1h each got 1000 closed bars,
  0 gaps, labelled fresh; a repeat refresh stored 0; the chart renders in the browser.

**Bugs found and fixed during e2e**
- CCXT's `kucoin` class also lists perpetuals, so they were duplicated across both venues. Fixed
  with per-venue `market_types`.
- Lightweight Charts can't parse `oklch()` colors, which crashed the whole page. Theme colors are
  now converted to rgb, and an error boundary contains chart failures.

**Limitations**
- No scheduled or background refresh yet; bars are fetched on demand. Planned with the job
  mechanism in M7 or earlier if needed.
- Gap and freshness logic assumes 24/7 trading (correct for crypto). Session markets get calendars
  in M3/M4.
- KuCoin's exchange-reported data quality is not cross-checked against a second venue.
- Instrument names for crypto are `BASE/QUOTE type`; CCXT doesn't provide full asset names.
- Exchange terms of use apply to the public data; reviewed before any redistribution (M12).

## Milestone 3: Iranian markets (TSE, IFB)

**Discovery (2026-10-17, dev machine, no VPN):** `cdn.tsetmc.com` JSON API and
`search.codal.ir` are reachable with no key. Findings that shaped the design:
- **Units are IRR.** Turnover ÷ volume equals the VWAP-level price on every day checked.
- **Venue from ISIN prefix,** verified against TSETMC's own `flow` field. TSE: IRO1, IRR1, IRT1.
  IFB: IRO3, IRO5, IRO7 (base market), IRR3, IRT3. IRTK (flow 7, commodity funds) is excluded.
- TSETMC spells names with Arabic ي/ك; Codal uses Persian ی/ک.
- **Official close is not a trade price.** `pClosing` falls outside high/low on 285 of 4,247
  Foolad trading days because of the base-volume rule.
- **TSETMC's adjustment list is incomplete.** It misses 5 of Foolad's capital increases. The
  reference price (`priceYesterday`) vs previous official close finds all 27 events, each
  explained by a listed adjustment and/or a share change.
- **TSETMC's responses are not stable.** The same request a few hours apart dropped a record
  (2023-03-27) and zeroed a field (open of 2025-07-29).
- Legacy `old.tsetmc.com …A=1` no longer returns adjusted prices.

**Built**
- `app/persian.py`: normalization (ي/ك → ی/ک, Persian/Arabic digits, ZWNJ and spacing
  insensitivity), Jalali ↔ Gregorian conversion via `jdatetime`, Tehran time (UTC+03:30).
- Search: a normalized `search_text` column (symbol, names, ISIN, plus a space-free copy);
  exact symbol matches rank first. Migration `0003` backfills existing rows.
- `TsetmcAdapter` (one rate-limited, cached client shared by TSE and IFB): instrument sync,
  full daily history, corporate actions (adjustment list and share changes), and a trading
  calendar derived from TEDPIX (4,306 days).
- Bars: candle close = last trade, with `official_close`, `turnover`, `trades` and `ref_price`
  stored. Daily bars of session markets are keyed by trading date at 00:00 UTC. No-trade
  sessions are counted, not stored.
- Calendar-aware freshness ("N trading days behind") and gaps (trading days without a bar).
- Adjustments are inferred at read time and classified as `explained`, `unexplained`
  (consecutive sessions, applied but flagged) or `data_gap` (sessions missing in between, not
  applied). Prices are adjusted; volume and turnover are not.
- `refresh?full=true` re-fetches everything and upserts, filling holes from degraded responses
  without deleting anything.
- Codal: `CodalClient` with symbol search, exact-symbol filter, Jalali → UTC conversion,
  and links to the disclosure page and Excel file. Direct PDF links returned HTTP 400, so they
  are not shown. API: refresh, list, reachability check.
- UI: Persian RTL header (symbol, name, ISIN), adjusted/unadjusted and rial/toman toggles,
  Jalali + Gregorian dates, an adjustment table with status, "Re-fetch all", an RTL
  disclosures list, and Codal on the Data sources page.

**Tests (executed 2026-10-17)**
- Backend: 60 passed, 3 skipped (live) on **SQLite and PostgreSQL 17**. Live TSETMC, Codal
  and KuCoin tests passed (`FORSYN_LIVE_TESTS=1`). `ruff` clean.
- Frontend: 15 passed; `tsc -b` clean; build OK.
- End-to-end on PostgreSQL with real data:
  - TSE: 703 instruments (557 equity incl. 3 rights, 146 ETFs). IFB: 698 (491 equity,
    207 ETFs). Counts match the market-watch probe exactly.
  - Persian search variants (Arabic ك, no space, ISIN fragment) all find Foolad.
  - Foolad: 4,659 records, of which 4,244 bars were stored, 414 no-trade sessions skipped and
    1 degraded row rejected.
  - Adjustments: 27 explained + 2 data gaps (not applied). The cumulative factor (0.001671)
    equals an independent offline computation, and the share count grew 122.5×.
  - 40 Codal filings stored with correct Tehran → UTC times.
  - Chart, RTL, toman toggle and crypto page all checked in the browser.

**Bugs found and fixed during M3**
- TSETMC instruments had no `name_fa`, so the RTL layout never applied. Found only in the
  e2e check; a backend test now covers it.
- Searching without spaces ("فولادمبارکه") failed. Fixed with the space-free copy in search text.
- Adjustment inference created false events across missing sessions. Fixed with calendar-based
  `data_gap` classification.

**Limitations**
- Daily bars only (TSETMC). Intraday data is out of scope for swing horizons.
- The calendar comes from TEDPIX history, so it's only as current as the last index record. A
  bar for date D counts as closed from 00:00 UTC on D+1 (conservative).
- The current price-limit band (`staticThreshold`) and market board/sector are not stored yet;
  they're needed for the risk gate in M10.
- Codal: titles and links only; financial statements are not parsed yet (M8 fundamentals).
- Instruments missing from the market watch are deactivated on sync. Long suspensions could be
  deactivated wrongly; history is kept.
- Use of TSETMC/Codal data is for personal research; terms need reviewing before any
  redistribution (M12).

## Milestone 4: Other market adapters

**User decisions (2026-10-17):** Yahoo keyless now, Twelve Data later (when a free key is
provided). Gold: Iranian gold (TGJU), global spot reference, COMEX futures and ETFs, tokenized
gold. USD/IRR: free market via TGJU.

**Discovery (dev machine, no VPN):**
- Yahoo chart API: OK keyless. Stooq: blocked by a JavaScript bot-check. Frankfurter (ECB):
  OK. Twelve Data, Alpha Vantage and FRED: reachable, keys needed. Nobitex history: 403.
- Yahoo has no spot gold (`XAUUSD=X` → 404). `USDIRR=X` (about 1.81M) matches no verifiable
  rate, so it's excluded.
- Yahoo `close` is split-adjusted. Hourly data covers about 730 days with no 4h interval;
  equity hours follow a :30 grid plus a zero-volume closing snapshot. FX volume is always 0.
- TGJU's gold ounce is close-only before 2006 (rejected). USD and coin series have some
  single-quote days (high = low).

**Built**
- `YahooAdapter`: symbol lookup and add-by-symbol (equity, ETF, FX, metal futures, index;
  crypto, mutual funds and non-metal futures are refused). 1h/1d bars with daily rows keyed by
  local trading date, the hourly session grid kept, FX volume stored as NULL, and
  dividends/splits as corporate actions. Calendars XNYS, FX and CMX are derived from SPY,
  EUR/USD and GC=F.
- `TgjuAdapter`: USD/IRR, EUR/IRR, Emami coin, 18k gram (Tehran calendar derived from the USD
  series) and the ounce reference (no calendar, so freshness is "unknown").
- Dividend back-adjustment (CRSP/Yahoo method). It applies only to equities and ETFs.
- Per-instrument `exchange` and `calendar`, plus `amount`/`ratio` on corporate actions
  (migration `0004`).
- Freshness and gaps per source: continuous (crypto), calendar (daily, session markets),
  day-level (intraday, session markets), or `unknown` (no calendar, e.g. XETRA, gold ounce).
- Vendor syncs never deactivate user-added symbols. Each series carries source notes
  (unofficial/delayed, split-adjusted, reference-not-venue), and the UI shows how many source
  rows the last fetch rejected.

**Tests (executed 2026-10-17)**
- Backend: 72 passed, 5 skipped (live) on **SQLite and PostgreSQL**. Live (5/5): KuCoin,
  TSETMC, Codal, TGJU, and **Yahoo dividend adjustment reproduces Yahoo's `adjclose` within
  1e-6 relative over 11,554 AAPL days**. `ruff` clean.
- Frontend: 17 passed; `tsc -b` clean; build OK.
- End-to-end on PostgreSQL with real data:
  - Yahoo: 21 instruments plus 3 calendars (20,981 days). SAP.DE was added by symbol;
    BTC-USD was refused.
  - SPY: 8,487 daily bars and 136 dividends, all explained; 3,480 hourly bars, fresh.
  - EUR/USD: 5,808 bars stored, 162 rejected. GC=F: 6,117 stored, 524 rejected.
  - TGJU: 5 series, with USD/IRR and the coin fresh against the Tehran calendar.
  - Charts and headers checked in the browser.

**Bugs found and fixed during M4**
- FX instruments offered dividend adjustment, and the note claimed adjustment when none was
  applied. Adjustment is now decided per instrument by one shared rule.
- Calendar gaps were described as "no trades" even when caused by rejected source rows. The
  wording is now neutral, and rejected-row counts are shown.

**Data-quality findings (rejected, never repaired)**
- Yahoo EUR/USD: the daily close sometimes falls outside high/low (about 5–10 days per year
  recently).
- GC=F: most inconsistent rows are from 2006–2011. SAP.DE: from 1998–2003.

**Limitations**
- No 4h for Yahoo (would need session-aware resampling); 1h history about 2 years.
- No calendar for non-US exchanges (freshness "unknown"). Yahoo symbols are its own IDs (no
  ISIN).
- FX pip size/value, spreads, swaps and contract specs need broker data. Planned with trade
  planning (M10).
- Futures are continuous front-month with roll jumps not adjusted; no contract-level data.
- Spot XAU/USD from an official API, plus Twelve Data, are pending a free key. ECB reference
  rates (Frankfurter) are reachable but not integrated.
- Yahoo and TGJU are unofficial with personal-use terms; review before any redistribution
  (M12).

## Milestone 5: Technical analysis

**Built**
- `app/marketdata/series.py`: one loader for the bars API and the analysis engine, so both see
  identical data (adjustments, calendar, freshness, gaps). The bars endpoint was refactored onto
  it with no behaviour change; all earlier tests pass unchanged.
- `app/analysis/indicators.py` (NumPy/pandas, pure functions): SMA, EMA, Wilder RSI, MACD,
  ATR, ADX/±DI, ROC, Bollinger (%B, bandwidth), realized volatility, OBV, relative volume.
  Missing volume is never treated as 0. Values stay NaN until there's enough history.
- `app/analysis/structure.py`: confirmed swing pivots (no look-ahead), S/R clustering
  (0.5 × ATR), 20-bar breakouts (confirmed/failed/pending), trend state (SMA50/200, slope,
  ADX/DI with evidence), momentum state, relative strength.
- `app/analysis/technical.py`: per-timeframe report computed over the full history (window only
  limits the overlays). Benchmarks: BTC for crypto, SPY for US equities/ETFs; none for
  TSE/TGJU/FX, with the reason given. Liquidity is traded value; spreads are unavailable.
  Multi-timeframe agreement is reported, never forced.
- Warnings surfaced: single-quote bars, missing sessions in the window, stale/unknown freshness,
  < 200 bars, < 1 year, unadjusted prices.
- **Annualization comes from the market's schedule,** not stored bars: calendar days per year,
  365 × 24/7 periods, or trading days × session bars per day for intraday. Before this fix,
  Foolad (suspended for months) was annualized with 137 periods; it's now 240 (Tehran calendar).
- UI: chart overlays (SMA 20/50/200, Bollinger, S/R price lines, breakout markers, RSI pane)
  with toggles, and an analysis panel (conclusions first, evidence and all values on demand)
  inside an error boundary.

**Validation (executed 2026-10-17)**
- Hand-computed: SMA/EMA seeding, Wilder RSI, true range, ROC, Bollinger with population SD.
- Properties: RSI/ADX bounds, EMA of a constant, flat series give RSI 50, undefined %B stays
  undefined, insufficient history gives NaN.
- **Cross-checked against the independent `ta` library** (tests only) after warm-up, on 1,500
  synthetic bars. SMA, EMA, RSI, MACD/signal, ROC, Bollinger, ATR, ADX and ±DI agree to 1e-7.
  OBV differs only by its arbitrary starting level (documented).
- **No look-ahead:** every indicator at bar t is identical whether computed on data up to t or
  on the full series.
- Backend: 91 passed, 5 skipped (live) on **SQLite and PostgreSQL**; live 5/5. Frontend: 19
  passed; `tsc` clean; build OK.
- Real data (Postgres): Foolad, SPY, AAPL (+21pp vs SPY over 120 bars), EUR/USD (volume
  unavailable), Emami coin, BTC computed in 0.2–1.1 s for up to 11,554 bars. Foolad's
  calendar-based annualization is 240; SPY hourly is 1,757 (251 × 7). The page and overlay
  toggles were checked in the browser; the console was clean after reload.

**Bugs found and fixed during M5**
- Volatility was annualized from the instrument's own bars, which is wrong for suspended stocks.
- A malformed analysis response could crash the page; the panel is now isolated by an error
  boundary.

**Limitations**
- Indicators run over stored bars; gaps aren't interpolated, so a long suspension compresses
  time.
- No TSE benchmark yet (TEDPIX isn't stored as an OHLC instrument). No sector relative strength.
- Support/resistance and breakout parameters (k = 5, 0.5 × ATR, 20 bars, 3-bar confirmation)
  are fixed defaults, not optimized. Their usefulness is for M6 to test, not to assume.
- No 4h for Yahoo/TSETMC/TGJU instruments (source limits); MTF uses the available timeframes.
- Analysis is computed on demand and not stored. Persisted, reproducible analysis runs come with
  the workflow layer (M7).

## Milestone 6: Quantitative engine and backtesting

**Built**
- `app/quant/stats.py`: return distribution, drawdown (depth, peak/trough/recovery, longest
  duration), Sharpe with the Lo (2002) standard error and 95% CI, historical and Gaussian
  VaR/ES, annualized return (only for >= 3 months of data), beta/correlation, correlation
  matrix (min 30 overlaps), moving-block bootstrap CIs (seeded, reproducible).
- `app/quant/backtest.py`: next-bar execution (signal at close t -> open t+1). Overnight gaps
  accrue to the old position. Per-leg costs (fee, half spread, slippage, sell-side extra),
  constant funding for perpetuals, a short-selling policy, and no fills on locked sessions
  (retried next bar). Long->short flips attribute each leg's cost to the right trade.
- Strategies: buy-and-hold, SMA cross (long-only or long/short), Donchian, RSI reversion.
  Walk-forward: 4 rolling folds, best in-sample Sharpe chosen from a grid that varies only
  numeric parameters (the user's mode is kept), then stitched out-of-sample results, IS vs OOS
  comparison and parameter stability. Regime breakdown labels bull/bear and high/low volatility
  using only past data, with warm-up bars excluded.
- Warnings: costs are assumptions, past != future, fewer than 30 trades, Sharpe CI includes
  zero, OOS < 1/2 IS (likely overfitting), blocked executions, IRR nominal returns.
- `app/quant/presets.py`: per-venue cost presets and constraints, labelled as assumptions.
  - Crypto spot 10 bps fee. Perpetuals 6 bps plus 3 bps/day funding, shortable.
  - TSE/IFB: buy ~0.37%, sell ~0.88% incl. tax, long-only, locked sessions not filled.
  - US stocks/ETFs: commission-free. FX: ~1 pip, shortable. Futures: rolls not modelled.
  - TGJU: reference quotes, flagged as not executable.
- Persistence: `backtests` table (migration `0005`) holds params, costs, constraints, adjusted
  flag, data range, bars, code version (git SHA, "+dirty") and the full result.
- API: `/api/backtest/strategies`, `/api/instruments/{id}/backtest/defaults`,
  `POST/GET /api/backtests`, `/api/backtests/{id}`, `/api/instruments/{id}/analysis/quant`,
  `POST /api/analysis/correlation`. Results are strict JSON (no NaN/inf).
- UI: Backtest page (form with editable assumptions; results with warnings first, metrics vs
  buy-and-hold with CIs, log-scale equity chart, walk-forward, regimes, trades,
  reproducibility, past runs) and a risk card on the instrument page.

**Validation (executed 2026-10-17)**
- Hand-computed: a 4-bar P&L with next-bar execution and costs, trade attribution, sell-tax
  and flip costs, short P&L, funding per day, drawdown depth and duration, Sharpe and its SE
  (closed form).
- Properties: the future doesn't alter the past (all strategies), the last signal is never
  executed, costs reduce equity monotonically, trade returns compound to total equity, a zero-
  drift random walk shows no significant edge, and Gaussian VaR99 ~ 2.326 sigma.
- Backend: 119 passed, 5 skipped (live) on **SQLite and PostgreSQL**; live 5/5. Frontend: 21
  passed; `tsc` clean; build OK.
- Real data (Postgres):
  - **SPY buy-and-hold 1993-2026: CAGR 10.8%, max DD 55.2%, vol 18.5%**, all matching
    published SPY figures.
  - SMA 50/200 on SPY: DD 33.7% vs 55.2%, CAGR 9.5% vs 10.8%.
  - BTC and EUR/USD SMA strategies: flagged "no evidence of an edge" and "likely overfitting"
    (OOS Sharpe 0.06 vs IS 0.87 for BTC).
  - Foolad Donchian: 60 trades, 14 executions blocked on locked sessions, about 2% round-trip
    costs.
  - Browser checked; console clean after reload.

**Bugs found and fixed during M6**
- Bar spacing in days assumed nanosecond timestamps, but pandas 3 uses microseconds, so funding
  was understated 1000x.
- A Sharpe of about 1e17 on a constant series (float-noise variance); now undefined.
- Drawdown duration used an undefined variable.
- Regime labels assigned "bear" before SMA200 existed.
- Long->short flip costs were all charged to the closing trade.
- Walk-forward silently replaced the user's long_short mode with long_only.
- Buy-and-hold produced meaningless trade warnings and a walk-forward.
- The IRR nominal-returns caveat was buried in the notes.

**Limitations**
- Single-instrument backtests; portfolio exposure and position sizing come in M10/M11 (risk
  limits are still unconfigured by design).
- Constant cost and funding assumptions; no historical funding, borrow fees or order-book
  impact. Futures rolls aren't modelled.
- No survivorship-bias control: the instrument universe is today's listings, and delisted names
  are only as complete as stored history.
- Walk-forward picks parameters by in-sample Sharpe from small fixed grids, so it's still
  exposed to multiple-testing bias. Report its OOS figures, not the best in-sample run.
- IRR results are nominal; no inflation or USD/IRR deflation built in yet.
- Backtests run synchronously (bounded to 20k bars). A job queue comes with M7.

## Milestone 7: LLM infrastructure

**User decisions (2026-10-17):** start with Mistral and support every free provider, routing to
the best answers available. VPN handling is automatic: providers are probed (cached 5 min,
"Re-check" button), and the best reachable models are used, so blocked ones are used when the
VPN is on and skipped when it's off. No local model download for now. Free-tier training on
prompts is acceptable for market analysis.

**Discovery (dev machine, no VPN, no keys):**
- Groq, OpenRouter, NVIDIA and Cerebras returned 403 (OpenRouter's public model list said
  "Access denied by security policy", which indicates geo-blocking).
- Mistral and Cloudflare are reachable. Gemini needs a key to tell. GitHub Models and the
  Hugging Face router are reachable.
- Ollama is installed and running, but no model is downloaded.
- Catalog: https://github.com/mnfst/awesome-free-llm-apis (fetched). Its model IDs and limits
  are treated as candidates only.

**Built**
- `app/llm/catalog.py`: Gemini, Groq, Mistral, Cloudflare, GitHub Models, OpenRouter (`:free`
  only) and Ollama, each with candidate models, tiers, our quality ranking, documented limits,
  data-use and free-tier notes, and key URLs.
- `app/llm/client.py`: one OpenAI-compatible client with error classification (timeout,
  unreachable, rate_limited, auth, forbidden, not_found, bad_request, server,
  malformed_output). It parses `Retry-After` (seconds or HTTP date) and
  `x-ratelimit-reset-*` ("1m2.5s", "450ms"), and lists live models per provider.
- `app/llm/gateway.py`: probing with a cached TTL. A model is used only if the provider's live
  list confirms it.
  - Eligibility filters: configured, reachable, confirmed, circuit closed, within RPM/RPD/
    account limits (counted from `llm_calls`, rolling 24h), context size.
  - Bounded retries with backoff, jitter and `Retry-After`; global attempt and time caps;
    per-provider concurrency limit; circuit breakers.
  - Structured output via Pydantic, with a repair round and failover.
  - Keys are never logged or returned.
- `app/workflow/engine.py`: durable runs and tasks with dependencies, idempotency keys (no
  duplicate runs), an in-process duplicate-execution guard, one attempt per task per execution
  (resume retries), and recovery of interrupted runs at startup. A readable failover summary is
  stored on failed tasks.
- `llm_selftest` workflow (probe, then fast and strong structured checks with a deterministic
  answer check). Migration `0006`: `llm_calls`, `llm_provider_state`, `workflow_runs`,
  `workflow_tasks`.
- API: `/api/llm/providers`, `POST /api/llm/providers/check`, `/api/llm/calls`,
  `POST /api/workflows/selftest`, `/api/workflows`, `/api/workflows/{id}`,
  `POST /api/workflows/{id}/resume`.
- UI: **AI providers** page (status, required env var names, confirmed models, limits, 24h
  usage, circuit state, data-use notes, re-check, self-test with resume, failover log).

**Tests (executed 2026-10-17)**
- Backend: 136 passed, 5 skipped (live) on **SQLite and PostgreSQL**. The LLM suite uses a
  scripted fake HTTP layer and covers:
  - probing and verification, TTL caching, routing to the best model, and fallback when
    geo-blocked;
  - 5xx failover with bounded retries and backoff, `Retry-After` honoured vs too long;
  - auth error opening the circuit, budget exhaustion, the global attempt cap, and the
    no-fabrication error when all providers fail;
  - tier fallback, JSON repair then failover, and keys never leaking (only sent to their own
    provider);
  - a workflow that is incomplete during an outage and then resumes, without re-running the
    completed step and without a retry storm;
  - idempotency, crash recovery, and the API never exposing keys.
- Frontend: 23 passed; `tsc` clean; build OK.
- Live (no keys): all providers report "no key set". The self-test ends **incomplete** with a
  clear reason and can be resumed. The console was clean.

**Not yet verified (needs a key):** a real completion through any provider, live model-ID
confirmation, real rate-limit headers, and Gemini's location restriction. Add `MISTRAL_API_KEY`
(and optionally Gemini/Groq for use with VPN), restart, then use Re-check and Run self-test.

**Extension (user request, 2026-10-17): more providers and paid options**
- Added Z.ai (GLM-4.7/4.5-Flash free, GLM-5.3 paid), DeepSeek (reasoner/chat, paid) and Moonshot
  Kimi (paid). Reachability without VPN: Z.ai and DeepSeek reachable (401 = needs key);
  Moonshot's international endpoint is blocked (403), so it needs the VPN.
- Paid policy: free-only by default. A paid model is used only if `FORSYN_LLM_FREE_ONLY=false`
  AND its provider is in `FORSYN_LLM_PAID_PROVIDERS`, with a daily token cap per provider
  (default 200k, counted from `llm_calls`). Free models are tried first by default
  (`FORSYN_LLM_PREFER_FREE`).
- Custom OpenAI-compatible providers via `FORSYN_LLM_CUSTOM_PROVIDERS` (validated JSON;
  clashes and invalid entries are reported). Custom models count as **paid unless declared
  free**.
- Keys are now looked up by env-var name (process env, then `.env`), so custom providers need
  no code change. Key values are still never logged or returned.
- `GET /api/llm/policy`. The UI shows a cost-policy card, paid badges and ignored config.
- Tests: 7 new backend tests (paid blocked by default, both opt-ins required, prefer-free vs
  best-answers ordering, token cap, custom provider routing and key isolation, custom default
  paid, policy endpoint) and 1 new frontend test.
- Not verified live: no keys for these providers yet. Model IDs (e.g. `glm-5.3`, `kimi-k3`) are
  candidates until the provider's live list confirms them; unconfirmed models are never used.
- No price table is built in (prices change); spending is bounded by the token cap. Check
  provider pricing yourself before enabling paid use.

**Live verification with Z.ai (2026-10-17, user's key, no VPN)**
- The key was on a commented-out line in `.env` with the example's trailing comment. The line was
  uncommented and the comment stripped; the value was never printed.
- `/models` authenticated, but Z.ai omits its free models from the list: it returned
  glm-4.5/4.5-air/4.6/4.7/5/5-turbo/5.1/5.2/5.3/5.3-flash/5.3-flashx.
- Z.ai's pricing page (docs.z.ai/guides/overview/pricing) confirms GLM-4.7-Flash and
  GLM-4.5-Flash are **free**. Everything else is paid, e.g. GLM-5.3 at \$1.40/M input and
  GLM-5.3-Flash at \$0.15/\$0.50 ("limited-time free" applies to cache storage only).
- New: models marked `listed=False` are confirmed by a 1-token test call, **only if free**
  (paid models are never test-called). An empty reply from a reasoning model counts as
  confirmed. Probe calls are recorded in `llm_calls`. 2 new tests.
- Result: all 3 GLM candidates confirmed; `glm-5.3` is paid and excluded under free-only.
  Self-test **completed**: fast and strong checks answered correctly (17 + 25 = 42, Tehran) and
  passed schema validation.
- Real failover observed: `glm-4.7-flash` returned 429 code 1305 ("service may be temporarily
  overloaded", server-side, not our quota) three times, then the gateway used `glm-4.5-flash`.
  Latency of the free models is 10–20 s.
- Backend tests: 145 passed.

**Bugs found and fixed during M7**
- The workflow engine retried a failed task up to the cap within a single execution (a retry
  storm that left nothing for resume).
- Tests would have run startup recovery against the real database; the test client now uses a
  no-op lifespan.
- Millisecond rate-limit reset headers ("450ms") weren't parsed.

**Limitations**
- Model quality ranking is our judgement, not a benchmark. Documented limits are unverified
  until observed; budgets count our own calls only (other apps sharing a key are invisible).
- Token-per-minute limits aren't enforced (only requests). Cloudflare's neuron budget isn't
  modelled; it's handled through its 429 responses.
- No response caching yet (planned with the agents in M8, keyed on inputs and data timestamps).
- Workers are in-process threads (single-user deployment); no external queue.

## Milestone 8: Specialist agents

**Built**
- `app/agents/evidence.py`: deterministic evidence packs with stable ids. Agents interpret this
  evidence; they never compute it.
  - **Technical (T\*)**, per stored timeframe: close, trend and momentum states, SMAs, MACD,
    ATR and volatility, nearest support/resistance, breakouts, relative strength, relative
    volume and liquidity. It also says explicitly when there's no resistance or support on one
    side, and gives ATR reference levels (close ±1/2/3 ATR).
  - **Quantitative (Q\*):** buy-and-hold return, Sharpe with CI, drawdown, VaR/ES,
    distribution, regime results, and three strategy backtests with walk-forward OOS vs IS.
  - **Fundamental (F\*):** identity, corporate actions, Codal filings, the IRR return vs the
    free-market USD/IRR rate (i.e. USD terms), and an explicit missing-data list per asset
    class.
- `app/agents/schemas.py`: Pydantic reports per role (bias, confidence, horizon, summary, cited
  key points and risks, invalidation, missing info, assumptions, plus entries/stops/targets,
  statistics/robustness/limitations, thesis/catalysts). Deterministic guards:
  - citations must exist (the pack's `notes`/`missing` may also be cited);
  - **every number in a claim must appear in the pack**;
  - "insufficient_evidence" requires confidence <= 0.4;
  - the trend map only uses timeframes that have evidence;
  - levels must be plausible, stops and targets need prices, targets must lie in the bias
    direction, and stops sit beyond the entry they protect.
- `app/agents/runner.py`: role prompts plus common rules (evidence only, cite ids, no invented
  numbers, independence, uncertainty, no return promises). Gateway `structured(check=...)` turns
  guard failures into a repair round, then failover. Input-hash caching (7 days) covers
  evidence, prompt version and schema. Failed reports store the actual rejection reasons.
- `analysis` workflow: a deterministic `evidence` task, then three independent agent tasks.
  The idempotency key is instrument + latest bar + prompt version; `force` re-runs. Migration
  `0007` adds `analyst_reports`, which stores the exact evidence, report, model and prompt
  version.
- Gateway: per-model extra request options (Z.ai GLM Flash with thinking **disabled**: measured
  2.6x faster and 6x fewer tokens), per-provider timeouts (Z.ai 180 s), per-call deadlines
  (agents 900 s), timeouts retried at most once.
- Engine: `submit` marks a run pending before returning (fixes pollers stopping on a stale
  "incomplete").
- API: `POST /api/instruments/{id}/agents/run`, `GET /api/agent-runs/{id}`,
  `GET /api/instruments/{id}/agent-runs`. UI: **AI analysts** panel (conclusions first,
  hoverable evidence chips, role sections, the evidence each analyst saw, model used,
  incomplete state with resume).

**Tests (executed 2026-10-17)**
- Backend: 158 passed, 5 skipped (live) on **SQLite and PostgreSQL**. The agent tests cover
  fabricated citations, invented numbers, invented timeframes, implausible or wrong-side
  levels, insufficient-evidence confidence, an end-to-end workflow with a repair round,
  **independence** (each request carries one role and one evidence family), cache reuse with
  zero LLM calls, LLM outage leading to incomplete with evidence kept, stored rejection
  reasons, and regressions for false rejections seen live.
- Frontend: 26 passed; `tsc` clean; build OK.

**Live runs on Foolad with the user's Z.ai key (free GLM Flash models), and what they taught**
1. Run 3 (v1): every analyst timed out at 90 s (reasoning models on large prompts), so the run
   was marked incomplete. Fixed with thinking disabled, longer timeouts and a single timeout
   retry. **Resume** then completed the same run without re-running the evidence step.
2. Run 3 content review: the technical analyst confused the bar count (4,244) with the price
   (4,540) and placed "bullish" targets below the price. That led to the grounded-number and
   direction guards.
3. Run 4/5 (v2/v3): the technical analyst was rejected because the evidence had **no**
   resistance above the price (the stock is at its highs), so no valid target existed. Fixed in
   the *evidence*: an explicit "no resistance above" item plus ATR reference levels.
   The remaining rejections were validator false positives (multi-entry stops, citing notes,
   numbers from notes), all fixed and covered by regression tests.
4. Run 6 (v4): **all three completed** in about 7 min. The technical report used ATR targets
   above the price (4663/4786/4909) and noted the missing resistance. The quant report quoted
   OOS Sharpes correctly. The fundamental report found the stock **lost about 11% in USD terms**
   over the past year despite +118% in rials. It also showed an invented 1w/1m trend, which
   added the timeframe guard (v5).
5. Final run (v5): **all three completed and passed every guard.** Technical: bullish 0.85, trend map limited to the real 1d timeframe, targets at ATR levels above the price. Quant: neutral 0.5, flags the 72% max drawdown and small backtest samples. Fundamental: neutral 0.4, built from capital changes and filings, with financial data listed as missing.

**Limitations**
- Free GLM Flash models are slow (about 2–7 min per analysis) and sometimes overloaded (429
  code 1305); runs can end incomplete and need a resume. More providers (Mistral, or
  Gemini/Groq with VPN) would add depth.
- Guards check grounding and consistency, not judgement. A report can still weigh evidence
  poorly. Example: one stop equal to one of its entry candidates (valid only for the other
  entry). The M10 deterministic trade planner and risk gate own trade levels.
- The fundamental analyst has little to work with (no financial statements, valuation, news or
  macro feeds yet). It correctly reports this as missing data.
- Analysts run sequentially within a run (independent information, not parallel threads).

## Milestone 9: Investment board

**Built**
- `app/agents/board.py`: the `board` workflow. It is bounded to a single round with capped list
  sizes, about 7 LLM calls plus repairs. Stages:
  - `inputs` (deterministic): loads the three reports and computes checks the board must
    address: bias disagreement or direct contradiction, weak analysts, a shared-data warning
    and short-selling availability.
  - `bull` and `bear` (independent): each builds its case.
  - `review`: contradictions, weak assumptions, missing evidence and at most 3 questions.
  - `clarify`: the named analyst answers from its own pack and report only, or says the
    question can't be answered.
  - `bull_rebuttal` / `bear_rebuttal`: one rebuttal per side.
  - `synthesis`: the decision, cited reasoning, bull and bear summaries, unresolved
    disagreements, uncertainties, invalidation conditions and what would change the decision.
- `app/agents/board_schemas.py`: Pydantic outputs and deterministic guards:
  - citations exist;
  - every argument cites at least one **source** evidence id, so model opinion is never enough;
  - numbers are grounded;
  - LONG needs a bullish analyst and SHORT needs a bearish analyst plus short availability;
  - disagreements must be preserved;
  - board confidence must be <= the most confident analyst.
- Re-run only on material change: the board idempotency key is a hash of the exact analyst
  reports. A re-analysis that reuses cached reports maps to the same board with no LLM calls;
  `force` re-convenes.
- Migration `0008`: `board_reviews` stores the decision, confidence, synthesis, deterministic
  facts and model. Stage outputs live on the workflow tasks.
- API: `POST /api/agent-runs/{id}/board`, `GET /api/agent-runs/{id}/board` (board for exactly
  these reports, or null), `GET /api/board-runs/{id}`, `GET /api/instruments/{id}/board-reviews`.
- UI: an **Investment board** section under the AI analysts. The decision comes first, then
  reasoning with evidence chips, unresolved disagreements, the app-computed checks, and
  collapsible debate details (bull vs bear with rebuttals, review findings, clarifications).
  An incomplete board shows Resume and no decision.

**Tests (executed 2026-10-17)**
- Backend: 166 passed, 5 skipped (live) on **SQLite and PostgreSQL**. The board tests cover:
  synthesis guards (forced consensus, confidence above the analysts, short not allowed, long
  without a bullish analyst, opinion-only citations, invented numbers, unknown ids); deterministic
  contradiction facts; and the full bounded workflow (exact call counts, case independence,
  clarification answered from the analyst's own pack, a repaired over-confident synthesis).
  Also: reuse when reports are unchanged, a 409 when the analysis is incomplete, and an LLM
  outage leaving the board incomplete with no decision, then resuming.
- Frontend: 28 passed (decision-first rendering, disagreements kept, convene/resume, no
  decision when incomplete); `tsc` clean; build OK.

**Live run (Foolad, analysis run 7, Z.ai free GLM Flash)**
1. Board run 8 (board-v1 on analysis run 7: technical bullish 0.85, quant/fund neutral):
   **completed** all 8 stages in about 23 min with no failovers. The decision was **WAIT**, 0.5
   (below the 0.85 cap), with 3 unresolved disagreements kept. The content review found
   **evidence wording that misled the models**:
   - "close above SMA50 (4540 vs 3068.86)" was read as SMA50 = 4540;
   - the historical per-regime buy-and-hold averages were read as the *current* regime, so the
     reviewer invented a bull/bear "regime contradiction" and the chair kept it.

   The clarification step pushed back correctly: the technical analyst answered that the bear
   classification is not supported, and other analysts said "not answerable from my evidence"
   instead of guessing. The fix went into the evidence:
   - trend items now read "close 4540 is above SMA50 3068.86";
   - the quant pack states the CURRENT regime and labels regime averages as HISTORICAL
     (agents-v6, board-v2, regression test added).
2. Re-run (analysis run 9, about 5 min; board run 10, about 15 min). Technical and quant were
   both bullish (0.7 / 0.65), fundamental neutral (0.3). SMA levels and the current regime were
   quoted correctly, and no false contradiction appeared. The board decided **WAIT, 0.4**. Two
   analysts agreeing did *not* raise confidence. The reasons:
   - RSI 86.1 overbought, with low relative volume;
   - a 72% historical drawdown;
   - the SMA-cross Sharpe CI includes zero;
   - no fundamental data.

   The real disagreements were preserved: whether the trend-following edge is statistically
   reliable (SMA-cross vs Donchian OOS), and whether to expect an overbought pullback vs trend
   continuation.


**Limitations**
- With only GLM Flash available, the "strong" tier falls back to the same fast models, so the
  advocates, reviewer and chair are the same model family. Model diversity would need more
  providers (Mistral key, or Gemini/Groq on VPN).
- The guards enforce grounding and consistency, not good judgement.
- The board makes no trade plan. Entries, stops, sizing and the independent risk veto are M10.

## Milestone 10: Trade planning and risk gate

**Built** (fully deterministic; no LLM)
- `app/trading/settings.py`: `RiskSettings`, validated with bounds. Capital per quote currency
  (rials for Iranian stocks). Required limits: risk per trade %, max position %, max total
  exposure %, max leverage, min reward-to-risk after costs, and max % of the 20-day average
  traded value. Optional: allow-short, entry-valid sessions, max-holding sessions. **No
  defaults**: missing values veto every plan.
- `app/trading/planner.py`: a plan is produced only for a board LONG/SHORT decision.
  - Entry: zone within 0.5 ATR of the last close.
  - Stop: 0.5 ATR beyond the nearest support/resistance within 3 ATR, else 2 ATR.
  - Targets: the next 1–2 opposite levels at least 0.5 ATR away, else 2/3 ATR. Each level states
    its method.
  - Unit economics: venue costs per side, TSE sales tax on sells, and perpetual funding for longs
    over max-holding (funding a short might receive is not counted).
  - Size: the minimum of the risk-per-trade, max-position, leverage (1x for unmargined
    instruments) and liquidity caps, rounded down (1 unit, or 1e-8 for crypto). The binding cap
    is reported.
  - Also: cancellation rules, the board's invalidation conditions, recent Codal filings (no
    forward calendar is connected) and limitations.
  - Holding period is **not estimated** (no validated evidence); the time exit uses the user's
    setting.
- `app/trading/risk.py`: the **independent gate**. It reloads market data and recomputes
  economics from the plan's levels instead of trusting the planner's numbers. Veto checks:
  - settings configured; data fresh; plan uses the latest bar; the board decision covers the
    latest bar;
  - executable prices (TGJU vetoed); TSETMC last session not locked at a single price (limit
    queue); short available at the venue *and* allowed by the user;
  - stop on the protective side and at least 0.5 ATR away; targets in the trade direction;
    reward-to-risk after costs at or above the minimum;
  - quantity > 0; loss at stop incl. costs within budget; position limit; leverage;
    total exposure; liquidity.

  Warnings: Yahoo data may be delayed; FX liquidity is assumed; exit timing not configured.
- Migration `0009`: `risk_settings` (single row) and `trade_plans`, which store the plan, the
  gate verdict and a snapshot of the settings used.
- API: `GET/PUT /api/risk/settings`, `POST /api/instruments/{id}/trade-plan`,
  `GET /api/instruments/{id}/trade-plans`.
- UI:
  - a **Risk** page (empty form; it lists the missing limits);
  - a **Trade plan & risk gate** section under the board: the APPROVED/VETOED verdict first,
    then levels with methods, reward-to-risk before and after costs, size and binding cap,
    every check with its detail, cancellation, invalidation, filings and limitations.

**Tests (executed 2026-10-18)**
- Backend: 172 passed, 5 skipped (live) on **SQLite and PostgreSQL**. Trading tests cover:
  - hand-computed unit economics (long and short);
  - no board or WAIT means no plan;
  - unconfigured settings veto, naming the missing limits;
  - a fully configured plan is sized within every limit and approved;
  - the gate recomputes and vetoes tampered plans (quantity 3x the risk budget, stop on the
    wrong side, an outdated decision, a short on spot, an unmet min reward-to-risk);
  - settings validation.
- Frontend: 30 passed (gate verdict first, unsized plan, risk page saves only what the user
  entered); `tsc` clean; build OK.

**Live checks (2026-10-18, Foolad, real stored data)**
- Real path: the latest board decision is WAIT, so there is no plan. The gate also reports
  that every limit is unconfigured. Correct.
- A *hypothetical* long, with illustrative settings that were **not saved**, built a sensible
  plan:
  - close 4540, ATR 123; stop 4294 (2 ATR: no support within 3 ATR); targets 4786 / 4909
    (2/3 ATR: no resistance above);
  - size 150,777 shares, bound by risk per trade (loss at stop 50.0M of 50M IRR).

  The gate **vetoed** it for two real reasons:
  - the last two sessions (Oct 13, 14) traded at a single price, i.e. limit-up queues
    (confirmed in the stored bars);
  - TSE round-trip costs of about 1.95% cut the 2-ATR target's reward-to-risk from 1.0 to
    0.47 after costs.

**Limitations**
- TSETMC daily price-limit bands are not stored, so gaps through the stop can't be bounded.
  Only single-price sessions are detected.
- Exposure counts no open positions yet (paper positions arrive in M11).
- Costs are venue presets (assumptions). There is no live order book, spread or funding feed.
- Holding period is not estimated. There is no forward event calendar (earnings, macro,
  unlocks).
- Plans are built on daily bars only.

## Milestone 11: Paper trading and monitoring

**Built** (no broker connection and no live orders; everything is simulated)
- `app/paper/simulator.py`: a pure, deterministic daily-bar simulator.
  - Pending limit orders fill in the entry zone, at the zone edge, or at the open on a gap.
  - No fill and no exit on single-price sessions (TSE limit queues / single quotes).
  - The stop is checked before the target in the same bar (the worse case). Gaps through the
    stop exit at the open. On the fill bar only the stop is checked.
  - Cancelled if a close lands beyond the stop before entry; expires after `entry_valid_bars`;
    time exit at the close after `max_holding_bars`.
  - The full position exits at the first target.
  - Net P&L: fees, spread and slippage on both sides, TSE sales tax on sells, perpetual
    funding for longs per day held.
- `app/paper/service.py`:
  - **Opening**: only from a gate-approved plan, once per plan. The risk gate is re-run at
    open time with the current paper exposure and the latest data.
  - **Exposure**: open and pending notional, fed back into the gate for every new plan.
  - **Simulation**: idempotent; it processes stored bars after `last_bar_ts` only, so there is
    no look-ahead.
  - **Manual actions**: cancel a pending order, or close an open position at the last close.
  - **Performance** per currency: realized net, win rate, average R, unrealized net, exposure.
  - **Monitor**: refreshes daily bars for instruments with active positions, simulates, and
    raises de-duplicated alerts (fills, stops, targets, expiries, locked sessions, stale data,
    failed refreshes, incomplete workflow runs). Status endpoint: workflow runs over 7 days,
    LLM ok/error per provider over 24 h, last monitor pass, unacknowledged alerts.
- A background monitor loop in the API (`FORSYN_PAPER_MONITOR_MINUTES`, default 60; 0 = manual
  only). Failures are logged and retried on the next tick.
- Migration `0010`: `paper_positions` and `alerts`.
- API: `POST /api/trade-plans/{id}/paper`, `GET /api/paper/positions`,
  `POST /api/paper/positions/{id}/close`, `GET /api/paper/performance`, `POST /api/monitor/run`,
  `GET /api/monitor/status`, `GET /api/alerts`, `POST /api/alerts/acknowledge`.
- UI:
  - an **Open paper position** button on approved plans;
  - a **Paper** page (performance per currency; a positions table with plan levels, fill,
    exit or mark, net P&L, R and an event log; cancel/close; Update now);
  - a **Monitor** page (alerts with acknowledge; workflow and AI-provider health).

**Tests (executed 2026-10-18)**
- Backend: 180 passed, 5 skipped (live) on **SQLite and PostgreSQL**. Paper tests cover:
  - the simulator rules, with hand-computed fills and P&L: limit fill then target; gap fills;
    stop before target in one bar; gap through stop; locked sessions; expiry;
    cancel-beyond-stop; time exit; short mirror;
  - the full flow (approved plan, paper order, exposure visible to the gate, synthetic bars,
    monitor fill and target, net P&L with costs, performance, idempotent re-run);
  - vetoed plans refused; re-check at open; cancel and double-close;
  - incomplete-workflow alerts de-duplicated, LLM health, acknowledge.
- Frontend: 32 passed; `tsc` clean; build OK.

**Live checks (2026-10-18)**
- A monitor pass on the real database raised one alert per real incomplete workflow run (the
  analysis runs #4/#5 from the M8 tuning and the first self-test). Status: 7 completed /
  3 incomplete runs in 7 days; Z.ai calls in the last 24 h: 92 ok / 63 errors (mostly 429
  overloads and the early timeouts).
- No real paper position was opened: the latest board decision is WAIT and no risk limits
  are configured (none are assumed).
- A *hypothetical* replay of the simulator on a year of **real Foolad bars** used every day as
  a start, a long entry, and 2-ATR stop/target (nothing stored):
  - 239 starts: 94 reached the target, 95 hit the stop, 46 expired/cancelled, 4 still active;
    no errors;
  - single-price sessions blocked fills 17 times and **exits 122 times**. TSE limit queues are
    a real exit risk the simulation now respects.

**Limitations**
- Daily bars only: intraday order (stop vs target) is unknown, so the worse case is assumed.
  Fills ignore queue position and partial fills.
- No scaling out (full exit at the first target), no trailing stops.
- Corporate actions during an open position are not applied to its levels.
- Exposure is tracked per currency; there is no FX conversion between currencies.
- Alerts are in-app only (no email or push).

## Milestone 12: Hardening

**Security review.** An independent read-only review of the backend and frontend, plus my own
checks. Nothing high-severity. Fixed:
- **Medium: cross-site writes (CSRF).** CORS stops a page from *reading* responses but not
  from *sending* a POST without a body, so any website could start AI runs (burning quota) or
  close paper positions. New `app/security.py` middleware refuses unsafe methods when the
  browser marks the request as coming from another site (`Origin` not a local host,
  `Sec-Fetch-Site: cross-site`, or `Origin: null`). The UI (same origin via the Vite proxy) and
  scripts without an Origin header are unaffected.
- **Medium: DNS rebinding.** The API now answers only to local host names
  (`FORSYN_ALLOWED_HOSTS`, default 127.0.0.1 / localhost / ::1).
- **Low:**
  - log redaction now also masks Bearer tokens and common key formats (`sk-`, `gsk_`, `AIza`,
    `ghp_`, …), and plain-text tracebacks;
  - Codal links are accepted only as https on codal.ir, in both the backend and the UI (no
    `javascript:` or `data:` links);
  - integer backtest windows reject floats and booleans with a 422 instead of a 500.
- **Bug found while adding tests:** TGJU free-market USD/IRR counted as *shortable* (every FX
  instrument did). Shorting now applies to Yahoo FX only; TGJU stays a non-tradable reference.

Checked and fine:
- **Secrets:** no keys in tracked files or git history (pattern scan); `.env` is git-ignored;
  keys are never returned or logged; DB URL and proxies are `SecretStr`.
- **Network exposure:** loopback binding for the API, UI and Postgres; CORS without
  wildcards.
- **Injection and code execution:** no raw SQL with formatting; no `eval`, `pickle` or
  `shell=True`.
- **Outbound HTTP:** every client has a timeout; TLS verification is never disabled.
- **Input limits:** bounded query parameters and backfills.
- **Model output:** never executed.
- **Frontend:** no `innerHTML`.

**Dependencies.** `pip-audit`: no known vulnerabilities. `npm audit`: 0 vulnerabilities
(2026-10-18). `pytest-cov` and `pip-audit` were added to the dev extras.

**Tests and coverage (executed 2026-10-18).**
- Backend: 206 passed, 5 skipped (live) on **SQLite and PostgreSQL**; line coverage **93%** (up from 92%).
- New tests:
  - Host / Origin / Sec-Fetch-Site protection;
  - redaction, including tracebacks;
  - Codal link filtering;
  - source error classification for TGJU and Codal (429, 4xx, 5xx, connection errors,
    timeouts, non-JSON);
  - TGJU parsing;
  - cost and constraint presets for every venue kind;
  - integer-parameter validation.
- Remaining low-coverage areas: the API lifespan and monitor loop (verified live) and network
  code paths of Yahoo, the registry and the LLM endpoints that need real services (covered by
  opt-in live tests).
- Frontend: 32 passed; `tsc` clean; build OK.

**Performance** (real Postgres, Foolad with 4,244 daily bars; the instrument page's calls):
technical analysis 0.43 s, quant statistics 0.30 s, multi-timeframe 0.23 s, bars 0.08–0.11 s,
search 0.09 s, a full backtest with walk-forward 0.71 s, a trade plan with the gate 0.04 s. No
optimisation was needed. The slow part is the free LLM providers (minutes per analysis), which
run in background workflows.

**Deployment and operations.**
- `scripts/start.ps1`: starts Postgres, waits for health, migrates, and opens the API and UI on
  loopback.
- `scripts/backup.ps1`: `pg_dump` inside the container, gzip, `docker cp` out (works with
  Windows PowerShell 5). A backup was **test-restored** into a scratch database: bars 66,269,
  instruments 3,097 and report counts all identical.
- `backups/` is git-ignored. README sections cover the security model, backups and the new
  environment variable.

**Licensing and source reliability.** `docs/DATA_SOURCES.md`:
- per source: access method, terms status (Yahoo and TGJU unofficial; exchange, TSETMC and
  Codal terms apply; personal research only, no redistribution), observed reachability and
  quirks, and how each is labelled in the app;
- the global data-integrity rules.

**End-to-end review.** Every page loaded against the real database with no crashes or page
errors (dashboard, instruments, Foolad's instrument page with analysts, board and trade plan,
sources, AI providers, risk, paper, monitor, backtest). All API calls returned 200 except one
health poll during a deliberate backend restart.

**Known limitations carried forward** (details in each milestone above):
- Free LLM providers are slow and rate-limited; with only Z.ai configured, the board's
  "strong" tier uses the same model family.
- No financial statements, news or macro feeds yet. No forward event calendar.
- TSETMC price-limit bands are not stored.
- Daily-bar simulation: intraday order is unknown, so the worse case is assumed.
- No authentication: single user on loopback by design.
- The GitHub remote is not configured: commits are local until a repository URL is provided.

## Post-M12: richer local quantitative evidence (2026-10-18)

The analysts now interpret more statistics that are computed locally in Python; the LLM still
computes nothing. All logic is market-generic: behaviour comes from venue/instrument metadata
(`constraints_for`, `reference_only`, venue kind, asset class, quote currency), never symbols.

**Added** (`app/quant/conditional.py`, `volatility.py`, `liquidity.py`, additions to `stats.py`;
wired in `app/agents/evidence.py`; `PROMPT_VERSION` → `agents-v7`)
- *Similar-state study*: today's state from SMA200 regime, RSI(14) zone, distance to the 52-week
  high, a 20-bar breakout in the last 5 bars and, on lock markets, the locked-up/down streak.
  Every past bar's state uses only data up to that bar. Features are dropped (last first) until
  ≥ 30 non-overlapping matches exist; the evidence names the features used and dropped.
  Forward 5/10/20-session returns: n (non-overlapping) and overlapping count, median, mean with
  bootstrap 95% CI, % positive, p10/p90, and the all-bars baseline. n < 30 → "SMALL SAMPLE".
- *Target-vs-stop hit rates* (`hit_rate_study`, callable by the planner later; not wired into
  it, so the risk gate is unchanged): ±1/2/3 ATR(14), entry next open, 20-session window,
  non-overlapping trades, Wilson CI; locked sessions are neither entries nor touches; a bar
  touching both levels counts as a stop. Short side only where shorting is allowed.
  Not computed for reference quotes (TGJU) → `missing`.
- *Volatility*: EWMA(0.94) 1/5/20-session sigma and price band, realized 20-session and 1-year
  sigma, calibration (share of past sessions outside the 95% EWMA band). GARCH(1,1) by SLSQP
  (scipy only), reported only if it converges with ≥ 500 returns, alpha > 0 and persistence
  < 0.998; otherwise the reason goes to `missing`.
- *Backtest robustness*: deflated Sharpe ratio (Bailey & López de Prado) for the best of the
  3 strategies, plus a trade-bootstrap 95% CI of each strategy's compounded closed-trade return.
- *Locked sessions* (lock markets only): share of locked bars (all/up/down, last 250), current
  streak, longest streaks, P(locked down tomorrow | locked down today) with Wilson CI (exit
  risk). For TGJU it is labelled "single-quote sessions" without the exit-risk line.
- *Cross-asset*: beta/correlation of daily and 5-session non-overlapping log returns after
  aligning prices on common dates (last 500 dates). References that are not stored are listed
  in `missing`.
- Technical pack (1d): the hit-rate line and a short locked-session line.

**Which statistic applies where**

| Statistic | TSE / IFB | Crypto spot | Crypto perpetual | US stock / ETF (Yahoo) | FX / metal futures (Yahoo) | TGJU reference |
|---|---|---|---|---|---|---|
| Similar-state forward returns | ✅ (+ lock feature) | ✅ | ✅ | ✅ | ✅ | ✅ (+ single-quote feature) |
| Hit rates | long; locks not executable | long | long + short | long | long + short (FX/futures) | ❌ reference quotes |
| EWMA / GARCH volatility | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| Deflated Sharpe, trade bootstrap | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ (backtests on quotes) |
| Locked-session stats | ✅ | n/a (note) | n/a (note) | n/a (note) | n/a (note) | single-quote days |
| Cross-asset | TEDPIX\*, USD/IRR, Tehran gold | BTC/USDT | BTC/USDT | SPY | none defined (note) | USD/IRR, gold (not itself) |

\* TEDPIX values are not stored (only its trading-day calendar), so the TSE market beta is
always in `missing` for now. Packs with < 100 daily bars list every skipped statistic.

**Prompt size** (characters of system + user message, real Postgres data, before → after)

| Instrument | Technical | Quantitative |
|---|---|---|
| Foolad (1702, TSE) | 5,090 → 6,107 | 5,113 → 9,920 |
| BTC/USDT (102, KuCoin, 3 timeframes) | 9,919 → 10,537 | 5,184 → 8,727 |
| ADA/USDT (28, KuCoin) | 4,678 → 5,344 | 5,198 → 9,263 |
| EUR/USD (3083, Yahoo, no volume) | 4,768 → 5,985 | 5,126 → 9,209 |
| AAPL (3078, Yahoo) | 4,852 → 5,495 | 4,821 → 8,674 |
| USD/IRR (3092, TGJU) | 4,488 → 4,811 | 5,072 → 8,800 |

The quant pack grows by ~75–95% (~1,000 tokens). Every pack built; no statement contains
NaN/inf/None. Only one TSE stock (Foolad) is stored, so a second TSE name was not available.

**Tests (executed 2026-10-18)**
- `tests/test_quant_conditional.py` (20): hand-checked synthetic series for state features
  (no look-ahead: truncated and future-modified series give identical past states), lock
  streaks, thinning, backoff, forward returns (constant growth, matched-only), hit rates
  (hand-built ATR = 2 bars: target, stop, timeout, short mirror, locked touch, locked entry,
  incomplete window, both-hit = stop), EWMA recursion, GARCH horizon variance and recovery of
  simulated parameters, Wilson, deflated Sharpe, trade bootstrap, lock stats, aligned beta.
- `tests/test_quant_evidence.py` (6): SYNTHETIC TSE stock with locks and a bonus issue, IFB
  stock with 80 bars (small-sample warnings), crypto spot and perpetual, US stock with SPY,
  FX without volume, TGJU reference: packs build, numbers finite, size < 14,000 chars, and each
  statistic appears or is explained in `missing`/`notes`.
- Full backend suite: SQLite **232 passed, 5 skipped** (live-network tests); PostgreSQL
  **232 passed, 5 skipped** (`TEST_DATABASE_URL`, Postgres 17). Frontend: `vitest` **32 passed**, `tsc -b` clean. `ruff` clean.
- The live analyst run on Foolad was not executed in this session (it calls the free LLM and
  writes reports into the user's database).

**Limitations**
- Similar-state matches are coarse buckets; overlapping and regime-dependent history means the
  CIs are optimistic. Results describe the past, not the future.
- Hit rates use daily bars (intraday order unknown, worse case assumed) and ATR, which locked
  sessions understate. Close-to-close forward returns are not executable on locked days.
- The deflated Sharpe with 3 trials uses a crude variance estimate.
- Cross-asset daily correlations are understated by non-synchronous closes; TEDPIX is missing.

## Follow-up: model choice per role (2026-10-18)

**Built**
- Gateway `prefer=(provider, model)`: the chosen model goes first, from either tier, and passes
  the same eligibility checks (configured, confirmed, paid policy, circuit breaker, budget). The
  usual chain follows as fallback. Unknown models are skipped and recorded.
- `app/llm/preferences.py` plus migration `0011` (`model_preferences`): saved defaults for
  technical / quantitative / fundamental / board. Unknown and disallowed-paid choices are
  rejected (422). An options list shows provider status and confirmation from the last check;
  building it makes no network calls.
- Runs: `POST .../agents/run` and `POST .../board` take an optional
  `{"models": {...}}` (defaults when omitted), stored in the run input:
  - the idempotency key includes a short hash of the choice, so a different choice is a
    different run;
  - board stages use the board choice; clarifications use each analyst's own choice;
  - the cache key includes the chosen model, and a cached report is reused only if that
    model wrote it.
- UI: a **Models** picker on the analysts panel (remember-as-default, the run's chosen models,
  "fell back" note per report), the board uses the board choice, and a **Default models per
  role** card on the AI providers page.

**Bugs found and fixed during live checks**
- Cloudflare `gpt-oss-120b` is a reasoning model. At default effort its hidden reasoning used the
  whole 3,000-token budget and the JSON was cut off, so the call was rejected as malformed. It now
  sends `reasoning_effort: "low"` (complete answer in about 2,450 tokens).
- A cached report written by a *fallback* model was reused under the chosen model's key, so the
  chosen model was never retried. Now reuse needs a report written by the chosen model.
- Run keys with long model ids overflowed the 200-character key column on Postgres (500 error).
  The key now holds a hash of the choice.
- A rate-limited **repair** call (Z.ai free tier: one request at a time) dropped a model that
  had answered. The repair now waits once (respecting Retry-After) and retries.

**Tests (executed 2026-10-18):** backend 240 passed, 5 skipped on SQLite and PostgreSQL;
frontend 33 passed; `tsc` clean; build OK. New tests cover:
- preference validation (unknown, paid);
- per-role routing and per-run overrides;
- cache separation, including no reuse of fallback reports;
- fallback for an unavailable choice;
- board vs clarification routing;
- long-id key length on Postgres;
- cross-tier `prefer`;
- the rate-limited repair retry;
- the picker UI.

**Live (Foolad, choices passed per run, saved defaults untouched)**

| Role | Chosen | Answered by | Why |
|---|---|---|---|
| Quantitative | Cloudflare gpt-oss-120b | gpt-oss-120b | As chosen, after the reasoning-effort fix |
| Fundamental | Cloudflare Llama 3.3 70B | Llama 3.3 70B | As chosen. In an earlier run its output failed the evidence guards and fell back |
| Technical | Z.ai GLM-4.7-Flash | GLM-4.5-Flash | GLM-4.7 answered and was repaired, but its output still failed the guards, so the fallback was correct |
| Board | Cloudflare gpt-oss-120b | gpt-oss-120b | All 6 board stages, about 7 min. The decision was WAIT 0.55; clarifications ran on the fundamental analyst's chosen Llama |

**Limitations**
- Mistral's key works, but its account limit is 0 requests/minute until the free plan is
  activated in the Mistral console. It is tried in fallback chains and fails with 429 each time.
- Guards keep weaker models honest but can reject them often. Llama 3.3 70B on the fundamental
  pack and GLM-4.7-Flash on the technical pack fail validation some of the time, and the report
  then shows the fallback model.
- Cloudflare's free tier is about 10,000 neurons/day shared across models. Heavy use falls back to
  Z.ai.

## Follow-up: Kronos forecast analyst (2026-10-19)

**Built**
- `app/forecast/kronos_model/`: Kronos model code vendored from shiyu-coder/Kronos @67b630e
  (MIT, LICENSE kept). Changes, each documented in the file headers:
  - package-relative imports instead of a `sys.path` hack;
  - no `tqdm`;
  - an option to return every sampled path instead of their average;
  - `huggingface_hub` and `einops` are optional (einops is only used in training code).
- `app/forecast/weights.py`: downloads `config.json` + `model.safetensors` from Hugging Face at
  **pinned revisions** (Kronos-small `901c26c`, tokenizer `0e01173`), verifies each against the
  SHA-256 Hugging Face publishes, caches them in `backend/.cache/kronos` (git-ignored), reads
  safetensors directly with torch, and loads strictly.
  - Why: PyPI's file host is unreachable from this network while Hugging Face and the PyTorch
    index are reachable. Only `torch` (CPU, installed with `--no-deps`) is needed.
- `app/forecast/engine.py` (market-agnostic):
  - **Current forecast:** 30 sampled paths from the last 128 daily bars for 5 and 10 sessions.
    Future dates follow the weekdays the market actually traded.
  - **Track record:** walk-forward from 20 past dates, 10 bars apart, using data up to each date
    only. Scored on direction hit rate with a Wilson 95% CI, MAE versus a no-change forecast, and
    10-90% band coverage.
  - **Reliability label:** demonstrated (direction CI above 50% AND lower error), weak (one of the
    two), or none.
  - **Guards:**
    - *plausibility*: a median outside the instrument's own historical 0.5-99.5% range of
      h-session moves is IMPLAUSIBLE, and its reliability is forced to none;
    - *out-of-range context*: a warning when the last close is more than 3 sd from the context mean.
- Cache table `forecast_cache` (migration `0012`), keyed per instrument + latest bar + config.
- Forecast analyst:
  - `K*` evidence and a `ForecastReport` schema (forecast summary, reliability, reason);
  - guards: the analyst can't rate reliability above the measured label, and confidence is
    capped at 0.4 (none) / 0.6 (weak);
  - workflow steps `kronos` (deterministic) → `forecast` (LLM);
  - **optional**: without torch, disabled, or too little history, it is recorded as *skipped* and
    the run still completes.
- **Board:** the three core analysts are still required. The forecast analyst is included when
  present: the reviewer can direct questions to it, and `K*` counts as source evidence.
- **Model choice:** a "forecast" role in Models / defaults.
- **UI:** a 4th card showing the reliability label, its reason and the forecast, or why it was
  skipped.

**Found while building (real data)**
- The first live run gave Foolad a 5-session forecast of **-40%**. I compared it against
  upstream's unmodified `KronosPredictor.predict`, which gave -40.0% against my -40.5%, so it is
  model behaviour, not a pipeline bug.
- Kronos z-scores each input window. With a 400-bar window, Foolad's last price was +4.1 sd above
  the window mean, and the model snapped back toward that mean. With a 128-bar window the 5-session
  forecast is +2.8%, but the 10-session one still collapses (-34%).
- This led to the plausibility guard and the out-of-range warning, and the default context was
  cut from 400 to 128 bars.
- CPU time was about 19 min per instrument (400 bars, 3 horizons, 24×8 track-record paths). It
  is now about 2.3 min (128 bars, horizons 5/10, 20×6 paths), cached per latest bar.

**Tests (executed 2026-10-19):** backend 253 passed, 5 skipped on PostgreSQL. On SQLite, the
last full run (before the two guard tests) gave 250 passed, 6 skipped; the extra skip there was
the PyTorch-only test, as PyTorch was not installed yet. Frontend 34 passed; `tsc` clean; build
OK. New tests cover:
- Wilson CI and reliability labels;
- each market's trading days;
- quantiles and **no look-ahead** in the track record;
- skill separating a right model from a wrong one;
- overlap disclosure;
- implausible-forecast and extreme-context guards;
- report guards (reliability ceiling, confidence caps);
- the full workflow with K-only evidence (independence) and caching;
- the board with and without the forecast analyst;
- the skipped path;
- weight download SHA-256 rejection and caching;
- the safetensors round trip;
- the UI card.

In tests a deterministic fake model stands in for Kronos.

**Live (real Kronos-small on CPU, real LLM)**

| | Foolad | BTC/USDT |
|---|---|---|
| Forecast 5 sessions (median) | +2.8% | +2.2% |
| Forecast 10 sessions (median) | -34.3% (**implausible**) | +1.4% |
| Track-record direction hits (5 / 10 sessions) | 40% / 53% | 55% / 35% |
| Error vs no-change (skill, 5 / 10 sessions) | -0.29 / -0.45 | -0.19 / -0.36 |
| 10-90% band coverage | 20-30% (ideal 80%) | 20-35% (ideal 80%) |
| Reliability | **none** | **none** |

- Foolad's end-to-end run #17 completed with all four analysts in 331 s. The forecast analyst
  answered "insufficient evidence", confidence 0.3, reliability none, and called the 10-session
  forecast implausible.

**Limitations**
- Zero-shot Kronos-small shows **no measurable skill** on these daily series so far: errors are
  worse than no-change and the bands are far too narrow (overconfident). Fine-tuning per market
  needs a GPU and the upstream qlib pipeline. Not done.
- 20 track-record dates is a small sample, so the confidence intervals are wide.
- CPU only: the 2 GB MX330 isn't worth the ~2.5 GB CUDA download.
- PyTorch is installed without `sympy`/`networkx`/`fsspec`, which PyPI's blocked host would
  supply. Inference doesn't need them; torch.compile and some advanced features would.

## Technical analyst upgrade (started 2026-10-24)

Goal: complete the technical analyst for TSE/IFB, international stocks/ETFs, FX, metals and
crypto without rebuilding it. Indicators, detections and setups stay deterministic; the LLM only
interprets them. Plan, approved 2026-10-24, with defaults: no live snapshots; breadth
unavailable.

| Milestone | Scope |
|---|---|
| TA-1 | Foundation: data-quality states, market rules, units, weekly/monthly bars, findings schema, config |
| TA-2 | Core indicators, market structure, S/R zones, regime, multi-timeframe matrix |
| TA-3 | Volume indicators, VWAP / anchored VWAP, approximate volume profile, liquidity; order flow UNAVAILABLE |
| TA-4 | Candlestick and chart patterns, gaps, Fibonacci, divergence |
| TA-5 | Elliott Wave candidates, cycles, relative strength extensions, advanced volatility |
| TA-6 | Setups and signal-family evaluation (event study, costs, walk-forward, CIs, multiple testing); confluence by family |
| TA-7 | Agent / API / UI integration, bounded evidence digest, docs, before/after feature matrix |

**Initial audit (2026-10-24)**
- Already implemented and tested:
  - OHLC validation, duplicates, incomplete candles, calendar gaps, freshness;
  - corporate-action adjustment (TSE inferred, Yahoo dividends), provenance;
  - SMA/EMA/RSI/MACD/ADX/ATR/Bollinger/ROC/OBV/relative volume, with no-look-ahead tests;
  - confirmed pivots, pivot-cluster levels, close-confirmed range breakouts;
  - trend/momentum states, relative strength, beta, locked sessions;
  - EWMA/GARCH, return distribution, tail risk;
  - backtests (walk-forward, costs, deflated Sharpe), planner + risk gate.
- Missing: everything else in the request, notably weekly/monthly bars, patterns, Fibonacci,
  Elliott Wave, VWAP, volume profile, cycles, divergence, a confluence layer and signal-family
  validation.
- Not available from any current source: bid/ask, order book, trade-level data, price-limit
  bands, sectors, market cap.
- Defect: traded value from adjusted close × raw volume (fixed in TA-1).

### TA-1: Foundation (2026-10-24)

**Built**
- `app/analysis/config.py`: `TechnicalConfig`, validated, with thresholds that were hardcoded.
  - Defaults reproduce earlier behaviour exactly.
  - Overrides via `FORSYN_TECHNICAL_CONFIG`; unknown keys fail.
  - `CALC_VERSION` and config hash in every report (`methodology`).
- `app/analysis/data_quality.py`: one state per series (valid / degraded / insufficient /
  invalid) plus coded issues with examples. Checks cover:
  - ordering, OHLC, history and warm-up;
  - stale data and refresh errors;
  - missing bars and uncertain adjustments, judged over the last 250 bars;
  - robust-z price spikes (trailing window, no look-ahead) and bad ticks (labelled
    retrospective);
  - volume spikes, zero volume, missing volume where expected;
  - stale identical bars; locked vs single-price bars;
  - unadjusted jumps, back-adjusted-not-executable, reference quotes, unknown units.
- `app/analysis/markets.py`: `MarketRules` per instrument, derived from metadata (no
  per-company rules). It covers 24/7 vs session, week anchor (Sat-Fri for Tehran), executable vs
  reference, volume availability, shortability, price-limit handling, FX pip, units.
- Units: `instruments.price_unit / volume_unit / tick_size / lot_size` (migration `0013`),
  filled at sync:
  - TSETMC: IRR per share/right/unit;
  - CCXT: price unit, spot volume in base, tick/lot from precision; derivative volume unit
    left unknown;
  - Yahoo: per share, quote per base for FX, USD per troy ounce for metal futures;
  - TGJU: per USD / coin / gram / ounce.

  Existing instruments get units on their next instrument sync.
- `app/analysis/resample.py`: weekly / monthly bars from daily bars, **completed periods only**,
  with the market's week, volume summed only when complete, and a bar count per period. The MTF
  endpoint now adds `1w` and `1mo` rows; agreement ignores timeframes with insufficient data.
- `app/analysis/findings.py`: shared `Finding` and `ModuleResult` schema:
  - kind: observation / rule / interpretation / validated;
  - status: provisional / confirmed / failed / retrospective;
  - timestamps, points, method, invalidation, data quality.

  Range breakouts are emitted in it (`modules`), alongside the unchanged legacy fields.
- Wired in:
  - technical report fields `data_quality`, `market`, `methodology`, `modules`;
  - a `[tf] data quality` T-item for the technical analyst;
  - risk gate check "data quality": veto when invalid / insufficient, warn when degraded;
  - UI quality line and derived weekly/monthly rows.
- Fix: traded value now uses unadjusted closes.

**Real data (dev DB, 2026-10-24)**
- Foolad: degraded. 117 of the last 250 trading days are missing (suspension), and 2
  possible corporate actions across missing sessions were not applied.
- BTC/USDT: degraded (DB 7 days behind; not refreshed).
- EUR/USD: degraded (8 missing days in the last 250).
- GC=F: valid (gaps only before 2012).

  The first version judged gaps over the full history, which marked every long series
  degraded; that is why the 250-bar window exists.

**Tests (executed 2026-10-24)**
- Backend: 271 passed, 5 skipped, on both SQLite and PostgreSQL. 18 of these are new, in
  `tests/test_ta_foundation.py`, covering:
  - config validation;
  - each quality state on synthetic series: constant prices, zero volume, spikes vs bad ticks,
    no look-ahead in spike flags, corporate-action jumps, stale repeats, locked vs single-price
    bars, missing bars recent vs old;
  - weekly bars hand-checked; partial weeks excluded; no look-ahead under truncation; Tehran
    weeks; monthly bars with missing volume; intraday input rejected;
  - market rules and units for 7 market types and the adapters;
  - findings vs legacy breakouts;
  - derived MTF rows;
  - the traded-value fix;
  - risk-gate veto / warn.
- A first PostgreSQL run overlapped with the SQLite run and gave 6 PermissionError setup errors
  in `test_agents.py`. They passed alone, and the full suite passed when re-run alone.
- Frontend: 35 passed (1 new); `tsc` clean; build OK; ruff clean.

**Limitations**
- Price-limit bands, tick size for TSE/Yahoo and holiday calendars beyond the reference-series
  calendars are not available without new data sources.
- Spike thresholds are heuristics, not calibrated; spikes are flagged, never removed.
- The derived weekly/monthly rows report trend and momentum only; other modules per timeframe
  come in TA-2.

**Next: TA-2, core indicators and structure.** Acceptance criteria:
- the missing trend, momentum and volatility indicators, each hand-checked and cross-checked
  against `ta` where it has them;
- no-look-ahead tests on every new series;
- provisional vs confirmed pivots, HH/HL/LH/LL, BOS/CHOCH;
- S/R zones with breaks, retests and invalidation;
- a configurable regime classifier;
- a multi-timeframe matrix with countertrend reporting.

### TA-2: Core indicators and structure (2026-10-24)

**Built**
- `indicators.py`, extended in place (no second engine):
  - trend: WMA, HMA, DEMA, TEMA, VWMA, KAMA, ALMA, % slope, Aroon, Supertrend, Parabolic SAR,
    Ichimoku (spans applied to the bar they cover, no lagging span), Donchian, rolling
    regression (slope, R², ±k·sd channel), efficiency ratio;
  - momentum: Stochastic, StochRSI, CCI, Williams %R, Ultimate, TSI, TRIX, DPO (no-look-ahead
    form), Fisher, RVI, Awesome, PPO;
  - volatility: Parkinson, Garman-Klass, Rogers-Satchell, Yang-Zhang, Keltner, Donchian width,
    trailing percentile rank, downside and gap volatility, bipower jump flags, rolling
    autocorrelation.
- The EMA/Wilder recursion is now vectorized; results are unchanged (the hand-checked and `ta`
  tests still pass).
- `technical.indicator_library`: latest values with family and warm-up length. Families are
  documented and exist so that correlated indicators are never counted as independent.
- `swings.py`:
  - confirmed swings (`confirmed_at` = swing bar + k) and provisional swings;
  - an alternating HH/HL/LH/LL sequence with an equal-high/low tolerance;
  - BOS/CHOCH evaluated bar by bar using only swings confirmed before that bar;
  - findings (rule, confirmed) carry invalidation levels.
- `zones.py`: S/R zones from swings, prior week/month (or day) highs/lows, weekly (or daily)
  floor pivots, 365-day and stored-history extremes, and SMA50/200.
  - Overlapping zones are merged.
  - Each zone records sources, families, independent-family count, touches, signed mean
    reaction, breaks, retests held/failed, ATR/percent distance and invalidation.
  - Its history is measured with today's bounds (documented as retrospective).
- `regime.py`: per-bar trend labels, computed without look-ahead. Direction uses the same vote
  as the trend state, so the two never contradict; "strong" also needs efficiency. It also
  labels:
  - volatility compression/expansion from trailing percentiles;
  - serial dependence and volatility clustering against ±1.96/√n bands;
  - noise, liquidity, and transitions.

  Every threshold is in `TechnicalConfig`, validated.
- MTF matrix:
  - each timeframe, including derived 1w/1mo, gets trend, momentum, structure, regime and the
    nearest zones;
  - `alignment` reports the dominant direction (highest timeframe with a trend), countertrend
    timeframes, and structure-vs-trend conflicts.
- Evidence pack: regime, structure, nearest zones and an oscillator line labelled as one
  correlated family. These replace the old pivot-cluster level items, so the same levels are not
  shown twice. Secondary timeframes get a brief version (BTC with 3 timeframes: 16.1k chars).
- UI: regime, structure and zone list; indicator library by family; countertrend and conflict
  notes. The legacy level list is shown only when no zones exist.
- `CALC_VERSION` is now `ta-2.0`.

**Found while building (real data)**
- PSAR differs from `ta` by up to 2%. `ta` tests for reversal before clamping the SAR to the
  prior two bars, and its clamp can pick the older low. Ours follows Wilder and is tested by
  hand.
- BTC showed "trend: uptrend" next to "regime: weak down", because the regime first took
  direction from +DI/-DI only. Fixed by using the same direction vote.
- Greedy clustering plus padding produced overlapping zones; they are now merged.
- Speed: vectorizing the EMA recursion and the resample sums removed about 1 s per Foolad
  report. Measured on an idle machine:

  | | Bars | Report | MTF (3 timeframes + derived) | Evidence pack |
  |---|---|---|---|---|
  | Foolad | 4,244 | 0.7-1.3 s | 0.4 s | 0.9 s |
  | BTC | 1,000 | 0.2-0.3 s | 0.3 s | 0.8 s |

**Tests (executed 2026-10-24)**
- Backend: 291 passed, 5 skipped, on both SQLite and PostgreSQL. The two runs were sequential,
  not overlapping.
- New in `tests/test_ta_core.py` (20 tests):
  - hand-computed WMA/ALMA/HMA;
  - exact DEMA/TEMA on a straight line;
  - regression and efficiency;
  - PSAR by hand;
  - Supertrend flip;
  - Ichimoku cloud uses only past data;
  - constant prices give undefined oscillators, not fake values;
  - range-volatility estimators by hand;
  - percentile, jumps, autocorrelation;
  - 17 indicators matching `ta` after warm-up;
  - no look-ahead for 24 new series;
  - swing confirmation offsets, labels, EH tolerance, provisional swings;
  - BOS/CHOCH using only previously confirmed swings, with truncation invariance;
  - zones: disjoint, touches, breaks, retests, families, dynamic flag;
  - regime: trend, range, threshold changes, compression, expansion, mean reversion,
    persistence, short history, liquidity, transitions without look-ahead;
  - alignment; MTF endpoint;
  - report and evidence across 10 synthetic market types.
- Updated: one TA-1 assertion (regime findings are interpretations, not rules) and one agent
  test wording (zones replace pivot-cluster level items).
- Frontend: 36 passed (1 new); `tsc` clean; ruff clean.
- Checked in the browser on Foolad and BTC: regime, structure, zones, the MTF matrix, and the
  countertrend and conflict notes (BTC: 4h countertrend vs 1d).

**Limitations**
- Trendlines, channels (other than regression/Donchian/Keltner), consolidation ranges, wick and
  body analysis and gap behaviour are not in TA-2. They come with patterns and gaps in TA-4.
- Zone statistics and regime labels are descriptive. No predictive value is claimed until the
  TA-6 evaluation.
- Floor pivots are derived from prior completed periods only; intraday "previous day" uses the
  exchange time zone.

**Next: TA-3, volume and tradability.** Acceptance criteria:
- the missing volume indicators: volume oscillator, A/D, CMF, Chaikin oscillator, MFI, Force,
  EoM, VPT, PVI/NVI;
- anchored VWAP from confirmed swings;
- an approximate volume profile from OHLCV, labelled as an approximation;
- liquidity metrics: gap frequency, liquidation time vs average daily traded value, halt and
  lock exposure;
- order flow returned as UNAVAILABLE;
- hand-checked and `ta` cross-checks, and no-look-ahead tests.

### TA-3: Volume and tradability (2026-10-24)

**Built**
- Volume flow in `indicators.py`: CLV, A/D, CMF, Chaikin oscillator, MFI, Force, Arms EoM, VPT,
  NVI/PVI, volume oscillator, up-volume share.
  - Cumulative lines become NaN from the first missing volume onward.
  - The library reports their 20-bar change, since the level depends on where history starts.
- `vwap.py`: anchored VWAP with volume-weighted ±1/2 sd bands.
  - Anchors: last confirmed swing high/low (with `known_from` = confirmation bar), last
    structure break, week/month to date (daily) or session (intraday). Anchors on the same bar
    are merged.
  - Slope, position in ATR, and close-only reclaim/loss/rejection events (rule findings).
  - Bar price: TSETMC traded value / volume when plausible (rescaled on adjusted series),
    otherwise the typical price; the basis is stated.
- `profile.py`: volume profile **estimated** by uniform allocation over each bar's range.
  - POC, value area (70%, adjacent-bin expansion), HVN/LVN (plateau-safe).
  - Fixed-range, prior and to-date week/month (daily) or session (intraday) profiles.
  - Acceptance or rejection vs the prior period's value area.
- `tradability.py`:
  - traded value (never back-adjusted), its 20-vs-60 trend, zero-volume share, Amihud;
  - capacity at configurable participation, and `notional` feasibility (API `?notional=`);
  - gap share and size in ATR, price-limit locks, missing sessions;
  - a `tradable` rule summary: true / false with reasons / null when not assessable;
  - spread, depth, impact and turnover-vs-market-cap explicitly unavailable.
- `order_flow` module: always `unavailable`, with the reason.
- Zones gain a "volume-based" family (anchored VWAPs + estimated POC/VAH/VAL). Zone clustering
  now caps merged width at 2 × tolerance and keeps zones disjoint.
- Evidence (primary timeframe): volume flow, VWAP, estimated profile and tradability items, plus
  "Order flow: UNAVAILABLE" in missing evidence. UI: VWAP, profile and tradability boxes.
- `CALC_VERSION` is now `ta-3.0`.

**Real data (dev DB)**
- Foolad: VWAP from TSETMC traded value; "accepted above value (2+ closes above VAH)" vs the
  prior week; tradability "NOT tradable now (locked up at the price limit)"; 48% of sessions
  gap ≥ 0.5 ATR.
- BTC: typical-price VWAP. The swing-low and CHOCH anchors fell on the same bar and are merged.
  No gaps (24/7).
- EUR/USD: VWAP, profile and volume flow unavailable; tradability "not assessable".
- Fixed after seeing real output:
  - HVN plateaus listed as several adjacent nodes;
  - duplicate same-bar VWAP lines;
  - zone chaining into one 2,300-wide BTC zone;
  - FX shown as "tradable" with no volume.

**Tests (executed 2026-10-24)**
- Backend: 306 passed, 5 skipped, on both SQLite and PostgreSQL (sequential runs).
- New in `tests/test_ta_volume.py` (15 tests):
  - volume flow by hand: CLV including no-range bars, A/D, CMF, VPT, NVI/PVI, up-volume share,
    MFI;
  - missing volume never becomes zero;
  - 7 cross-checks against `ta`;
  - no look-ahead for 8 volume series;
  - anchored VWAP and sd by hand, and the missing-volume cut-off;
  - exchange-value bar price with fallback and adjustment rescaling;
  - VWAP events;
  - anchors with `known_from`;
  - profile histogram, POC and value area by hand; plateau-safe HVN; acceptance rules; profile
    periods;
  - tradability measures and every blocking rule (zero volume, reference quotes, locks, FX
    not assessable);
  - gap statistics;
  - volume modules, zones and evidence across 10 synthetic markets;
  - the API `notional` parameter, including rejection of negative values.
- Frontend: 37 passed (1 new); `tsc` clean; ruff clean.
- Checked in the browser on Foolad (VWAP, profile and tradability boxes).
- Timing on an idle machine:

  | | Bars | Report | Evidence pack (all timeframes) |
  |---|---|---|---|
  | Foolad | 4,249 | 0.8-1.3 s | 0.9 s |
  | BTC | 1,000 | 0.3-0.5 s | 1.4 s |

**Limitations**
- Profiles from daily bars are coarse; intraday VWAP is bar-based, not trade-based.
- Liquidity capacity uses traded value only. With no order book, slippage and impact remain
  the stated cost assumptions.
- Breadth and market-cap turnover are unavailable (approved default: no full-universe sync).

**Next: TA-4, patterns and price behaviour.** Acceptance criteria:
- candlestick patterns with configurable geometry, context and confirmation/invalidation;
- chart patterns (H&S, double/triple tops/bottoms, triangles, wedges, flags, rectangles,
  cup & handle, broadening, harmonic/ABCD/Wolfe where feasible), each with explicit geometry,
  tolerance, swing requirements, breakout confirmation, target method, invalidation and
  provisional/confirmed status, keeping alternative candidates;
- gaps (type hypotheses, fill/hold), Fibonacci retracements/extensions with documented anchors;
- divergence on explicit pivot pairs with confirmation times and duplicate suppression;
- no-look-ahead tests for every detector.

### TA-4: Patterns and price behaviour (2026-10-24)

**Built**
- `candles.py`: 32 candlestick patterns as vectorized boolean rules.
  - Includes doji, spinning top, marubozu, hammer/hanging man, inverted hammer/shooting star,
    engulfing, piercing/dark cloud, harami, tweezers, kicker, inside/outside bar, morning/
    evening star, abandoned baby, three soldiers/crows, three inside/outside, rising/falling
    three methods.
  - Configurable geometry (fractions of the bar range) and prior-trend context from bars before
    the pattern (±0.5 ATR).
  - Zero-range (locked) bars are excluded.
  - Status: confirmed (close beyond the pattern extreme within 3 bars), failed (opposite close,
    or expired), provisional, or n/a for neutral shapes.
  - `candle_counts` records occurrences in the whole series for TA-6.
- `chart_patterns.py`: patterns from confirmed swings only, so `detected_at` is the
  confirmation of the last swing; status comes from later closes only.
  - Patterns: double/triple tops and bottoms, (inverse) H&S with a sloped neckline,
    least-squares trendline patterns (rectangle, ascending/descending/symmetrical triangle,
    rising/falling wedge and channel, broadening), diamond, flag/pennant (strongest pole among
    admissible consolidation lengths), (inverse) cup and handle (quadratic fit), rounding
    top/bottom, ABCD, Gartley/Bat/Butterfly/Crab ratio windows, Wolfe wave (approximation).
  - Each pattern documents its geometry, tolerance, breakout rule, target method and
    invalidation. Alternatives are kept.
- `gaps.py`:
  - opening gaps ≥ 0.5 ATR, full or partial;
  - context from the data: weekend/holiday, reopening after N missing sessions, overnight;
  - fill / held / open, and quick-fill failure;
  - type hypotheses (breakaway, continuation, exhaustion, with exhaustion retrospective after
    a fill);
  - stop-gap exposure.
- `fibonacci.py`: last, previous (with ABC projections and the measured move) and major
  confirmed legs; retracements 23.6-78.6%, extensions 127.2-261.8%. Each level lists the S/R
  zone sources it coincides with.
- `divergence.py`:
  - regular and hidden divergence on consecutive confirmed pivot pairs (5-60 bars apart);
  - indicators: RSI, Stochastic, MACD histogram, OBV, MFI and the benchmark ratio;
  - detection time = confirmation of the second pivot;
  - one finding per pair and type, with independent-family counts and only the latest pair
    per type;
  - breadth divergence unavailable.
- `Finding.to_dict` now converts numpy scalars, so every finding serializes to JSON.
- Report keys: `fibonacci`, `gaps`, `candle_counts`; modules: `candles`, `chart_patterns`,
  `gaps`, `divergence`.
  - Evidence: up to 3 non-failed chart patterns, recent decided or pending candles,
    divergences confirmed within 60 bars, a gap summary, and Fibonacci levels with confluence
    only.
  - UI: findings lists (newest first, with status) and a Fibonacci confluence box.
- `CALC_VERSION` is now `ta-4.0`. The pattern module has a ruff B023 exception: its lambdas run
  inside the same loop iteration.

**Real data (dev DB)**
- Foolad: confirmed inverse H&S (2026-09-13 → 09-14); provisional bull flag and bearish Wolfe
  candidate; a regular bullish divergence agreeing across 3 families; 119 gaps in the last 250
  sessions (57% filled quickly).
- BTC daily: double tops/bottoms confirmed and failed; no gaps (24/7).
- BTC 1h: inverse H&S confirmed; bull flag.
- Fixed after seeing real data:
  - flag pole mis-measured (it took the longest consolidation instead of the strongest pole);
  - the UI dropped the newest chart pattern (lists had mixed ordering).

**Tests (executed 2026-10-24)**
- Backend: 320 passed, 5 skipped, on both SQLite and PostgreSQL (sequential runs).
- New in `tests/test_ta_patterns.py` (14 tests):
  - single candles with trend context (hammer vs hanging man), locked bars excluded;
  - multi-candle patterns;
  - confirmation, failure, expiry, provisional status; candle no-look-ahead by truncation;
  - double top confirmed and failed; H&S and inverse;
  - symmetrical/ascending triangle, rectangle, breakout;
  - ABCD and Gartley ratios; flag pole and cup;
  - chart-pattern no-look-ahead (nothing detected early);
  - gaps: fill, suspension context, breakaway, too-recent state, weekend context;
  - Fibonacci levels, projections and confluence by hand;
  - regular bullish divergence with confirmation time, grouping and no-look-ahead;
  - report and evidence across 10 synthetic markets.
- Frontend: 38 passed (1 new); `tsc` clean; ruff clean.
- Checked in the browser on BTC.
- Timing on an idle machine:

  | | Bars | Report | Evidence pack |
  |---|---|---|---|
  | Foolad | 4,249 | about 1.0 s | 1.2 s |
  | BTC | 1,000 | 0.3-0.4 s | 1.0 s |

**Limitations**
- Pattern names are not evidence of edge. Nothing here is validated until the TA-6 event
  studies.
- Diamond, Wolfe and rounding patterns are approximations; flag and rounding detection is
  re-evaluated each bar (relative to the latest bar).
- Pattern tolerances are ATR-based defaults, not tuned per market. Tuning on the test set is
  out of bounds (TA-6).
- BTC's evidence pack is about 20k characters across three timeframes. The bounded LLM digest
  is TA-7.

**Next: TA-5, Elliott Wave and advanced analysis.** Acceptance criteria:
- a dedicated Elliott Wave module generating impulse candidates (with extensions, truncation,
  diagonals) and corrective candidates (zigzag, flat incl. expanded/running, triangle, W-X-Y);
- hard rules separate from guidelines; measured Fibonacci relationships; multi-degree nesting;
  alternative counts with invalidation and provisional/confirmed status; optional and
  configurable;
- cycles and seasonality with out-of-sample stability;
- relative-strength extensions (ratio, downside beta, correlation change, leaders/laggards);
- breadth unavailable;
- no-look-ahead tests.

### TA-5: Elliott Wave and advanced analysis (2026-10-24)

**Built**
- `elliott.py`, a dedicated optional module (`elliott_enabled`, `elliott_degrees` = (1, 2, 4) ×
  pivot k, `elliott_max_counts`):
  - candidates built from confirmed swings per degree;
  - complete impulses and diagonals (contracting/expanding, the only overlap exception);
  - wave 5 in progress, for every 5-swing window, with invalidation in wave 1 territory and a
    wave-5 cap when wave 3 is shorter than wave 1;
  - zigzags; regular, expanded and running flats (with documented implementation bounds: B ≤
    138.2% A, C ≤ 261.8% A); contracting triangles; W-X-Y.
  - Hard rules are enforced: counts failing them are discarded, never shown.
  - Guidelines are measured ("guidelines met n of m", not a probability), and the actual
    Fibonacci ratios are recorded.
  - Status comes from later closes; invalidation levels are explicit; nesting across degrees is
    listed.
  - The summary never presents a definitive count. Findings are `interpretation`, and the
    direction field is the implied next move (stated in details).
- `cycles.py`:
  - autocorrelation (lags 1-10, band, Ljung-Box);
  - periodogram dominant period with Fisher's g, *stable* only if significant and in agreement
    in both halves;
  - Hilbert phase only for stable cycles, labelled retrospective (zero-phase filter);
  - weekday/month/hour seasonality: step-wise Welch tests with Bonferroni, and the effect must
    keep its sign in the second half;
  - post-closure effect for session markets; expiry effects unavailable;
  - swing-leg and trend-label run durations.
- `relative.py`: ratio line on common dates, relative momentum 20/60/120, leader/laggard rule,
  beta and downside beta, volatility ratio, correlation change (Fisher z), benchmark-trend
  confirmation. Sector/peers unavailable.
- Modules `elliott`, `cycles`, `relative_strength` and an explicit `breadth: unavailable`.
- Evidence (primary timeframe): the Elliott summary with one latest viable count, a
  cycles/seasonality line, and a relative-strength line that replaces the old excess-return
  line on that timeframe.
  - To keep the slow-LLM size guard (< 14,000 chars for one timeframe), VWAP lines are capped
    at 3 and chart patterns at 2 in the pack.
- UI: Elliott candidates list (uncoloured: the direction is an implication, not the wave), and
  a box with the Elliott summary, cycles and relative strength.
- Speed: breakouts computed once; vectorized gap fill search, WMA/ALMA and CCI.
- `CALC_VERSION` is now `ta-5.0`.

**Real data (dev DB)**
- Foolad:
  - 14 viable Elliott candidates across 3 degrees, with no definitive count;
  - strongly significant return autocorrelation at lags 1-6 (Ljung-Box p ≈ 6e-33), consistent
    with price-limit dynamics;
  - the 202-bar period is not stable out of sample;
  - no seasonal effect survives.
- AAPL vs SPY: leader, beta 0.62, but the stored series show a 60-day correlation of −0.01 (vs
  0.41 before). That is unusually low for AAPL/SPY. The calculation and date alignment were
  checked; the stored Yahoo data was not verified against another source.
- Fixed after testing:
  - "expanded flats" with B = 7.7×A (bounds added);
  - wave-5 counts vanishing once new swings formed (now every window);
  - one real weekday effect making all other weekdays "significant" (step-wise testing).

**Tests (executed 2026-10-24)**
- Backend: 334 passed, 5 skipped, on both SQLite and PostgreSQL (sequential runs).
- New in `tests/test_ta_advanced.py` (14 tests):
  - a clean impulse with rules and measured guidelines;
  - three hard-rule violations never reported;
  - overlap allowed only as a diagonal;
  - wave-5 invalidation in wave 1 territory;
  - zigzag, expanded and running flat, and absurd proportions rejected;
  - triangle; disabled module; config validation;
  - no definitive count when several are viable; Elliott no-look-ahead;
  - AR(1) vs white-noise autocorrelation;
  - known 20-bar period found and stable vs noise not stable;
  - a planted Monday effect found alone, and rejected when its sign flips;
  - beta 1.5 recovered with downside beta and leadership;
  - report, evidence and breadth unavailability across 10 synthetic markets.
- Frontend: 39 passed (1 new); `tsc` clean; ruff clean.
- Checked in the browser on Foolad.
- Timing, measured with the preview server running:

  | | Bars | Report | Evidence pack |
  |---|---|---|---|
  | Foolad | 4,249 | 1.3-1.9 s | 1.1 s |
  | BTC | 1,000 | 0.4-0.5 s | 1.3 s |
  | AAPL | 11,554 | 2.1-2.2 s | 2.8 s |

**Limitations**
- Elliott counts are rule-generated candidates on swing geometry only; sub-wave structure (5-3-5
  etc.) is not verified inside each wave.
- Long histories are slower: AAPL (11,554 bars) takes about 2.1-2.2 s per report. A performance
  pass is part of TA-7.
- Breadth, sector/peer analysis and expiry effects remain unavailable for lack of data.

**Next: TA-6, setups and validation.** Acceptance criteria:
- candidate setups (breakout/breakdown, retest, mean reversion, trend pullback/continuation, new
  high/low, RS leadership, level reclaim, volatility expansion), each with entry conditions,
  trigger, maximum deviation, structural invalidation, ATR reference levels, targets,
  reward-to-risk, holding horizon, supporting and contradicting evidence, liquidity, gap, halt
  and limit exposure, expiry and data quality; no fills and no account sizing (the risk engine
  decides);
- an event-study evaluation per signal family:
  - next-bar entry, costs and spread assumptions, market execution limits, benchmark;
  - walk-forward out-of-sample; Wilson/bootstrap CIs; multiple-testing control;
  - MFE/MAE; results by regime;
  - a demonstrated/weak/none label;
- a confluence layer counting agreement by independent family;
- look-ahead and survivorship checks.

### TA-6: Setups and validation (2026-10-25)

**Built**
- `signals.py`: 8 signal families × long/short as boolean series from bars up to each close:
  - breakout;
  - retest of the broken level (failed breakouts excluded);
  - Bollinger + RSI mean reversion;
  - trend pullback to EMA20 under the trend label;
  - new 252-bar closing extreme;
  - benchmark-ratio leadership (only with a benchmark);
  - level reclaim (failed 20-bar breakdown);
  - volatility expansion after compression.
  - Each family lists the indicator families it is built from, so they are not counted again
    as confirmation.
- `validation.py`, an event study per family and direction:
  - **Execution:**
    - entry at the next open; skipped when that open gaps beyond 0.5 ATR or the session is
      locked;
    - exit at the close after 20 bars, moved to the next tradable close on locks;
    - trades never overlap.
  - **Costs:** the venue preset, including sales tax on the selling leg and funding for long
    perpetuals.
  - **Baseline:** unconditional entries every 20 bars with the same mechanics.
  - **Statistics:**
    - one-sided Welch test, then Holm across all tests run on the series;
    - bootstrap CI of the mean net return and Wilson CI of the net win rate;
    - median MFE/MAE in ATR;
    - excess return in 4 consecutive time blocks;
    - results by trend regime.
  - **Labels:** demonstrated / weak / none / insufficient / not_applicable (shorts where short
    selling is not allowed). Reference quotes are unavailable.
  - Parameters are fixed in config and are not fitted. "Walk-forward" therefore means
    out-of-sample stability across time blocks.
- `setups.py`:
  - **Candidate setups:** families that fired in the last 3 bars. Each carries:
    - entry reference and zone; next-open trigger with maximum deviation;
    - structural invalidation (broken level / reclaimed extreme / latest confirmed swing,
      else 2 ATR) and ATR levels;
    - zone targets (else 2/3 ATR); reward-to-risk before and after costs;
    - horizon, expiry, supporting and contradicting families;
    - exposure (tradability, gaps, price limits, missing sessions), data quality and the
      family's validation result.
  - Status is provisional, or failed once a close crosses the invalidation. No fill and no
    size.
  - **`lookahead_check`:** recomputes every signal on the first 80% of the history and
    requires identical output; otherwise validation is unavailable.
- `confluence.py`: votes from 10 indicator families, collapsed into 5 groups (trend, momentum,
  participation, structure, relative) by majority. The headline count is by group.
- Report keys `validation` and `confluence`; modules `setups`, `validation`, `confluence`.
- **Evidence (primary timeframe):**
  - one event-study line (labels, Holm count, look-ahead result, group agreement);
  - one line for up to 2 live setups.
  - To stay under the 14,000-character guard, the pack now lists one Fibonacci leg (the
    first with confluence).
- **UI:** group agreement, a setups list and a collapsible event-study table (net with CI,
  excess vs no signal, win rate with CI, Holm p, MFE/MAE).
- `CALC_VERSION` is now `ta-6.0`.

**Real data (dev DB, daily)**
- **No family is "demonstrated"** on Foolad, AAPL, BTC or EUR/USD.
- **Foolad:**
  - shorts are not applicable;
  - "new extreme long" is weak (n 39, net +10.1%/trade, p 0.036, Holm 0.25);
  - many entries are skipped for gaps beyond 0.5 ATR (58 of the breakout signals).
- **AAPL:**
  - breakout, new extreme and volatility expansion longs are weak (Holm 0.52-0.61);
  - trend pullback nets +2.65%/trade but only +0.71% over unconditional entries, so it is
    "none";
  - live setup: new extreme long, reward-to-risk after costs 0.21.
- **BTC (1,000 bars):** mostly none or insufficient.
- **EUR/USD:** 14 tests; one weak (retest long), the rest none.
- The look-ahead check passed on all four.
- **Fixed after testing:**
  - setups printed "validation None" on reference quotes;
  - added the excess-vs-no-signal column, so a positive net with a "none" label is
    explained.

**Tests (executed 2026-10-25)**
- Backend: 342 passed, 5 skipped, on SQLite and on PostgreSQL (sequential runs).
- New in `tests/test_ta_setups.py` (8 tests):
  - signals identical on truncated histories; look-ahead check;
  - hand-checked breakout, retest (and none after a failed breakout) and reclaim bars;
  - trade mechanics: overlap, return, MFE, costs, funding, gap and locked-entry skips;
  - a planted 6% edge is "demonstrated", while 20 random-signal series are all "none" (the
    test allows at most 2);
  - Holm values, shorts not applicable, reference quotes and short histories;
  - group confluence with unavailable families;
  - setup levels, expiry, no size fields, and failure after a close back below the level;
  - report and evidence across 10 synthetic markets.
- Frontend: 40 passed (1 new); `tsc` clean; build OK; ruff clean.
- Checked in the browser on AAPL.
- **Timing:** the TA-6 part takes about 0.26 s on AAPL (11,554 bars). Full-report timings on
  this machine were noisy during the session:
  - AAPL: TA-5 commit 2.3-4.5 s, TA-6 2.6-3.2 s;
  - Foolad: 2.4 s;
  - BTC: 1.1 s.

**Limitations**
- The event study validates the entry signal at a fixed 20-bar horizon. The setups' stops and
  targets are not simulated; MFE/MAE is given instead.
- Holm covers the tests on one series. Viewing several timeframes or instruments adds tests
  that are not corrected.
- The baseline is the instrument itself held without the signal, not a market index.
  Relative-strength leadership is the only family that uses the benchmark.
- Short histories (BTC 1,000 bars, IFB names) leave most families insufficient.
- Survivorship bias is stated, not corrected: delisted instruments are not stored.
- Confluence groups still overlap (all read the same prices), and confluence is not validated.

**Next: TA-7, integration and hardening.** Acceptance criteria:
- a bounded evidence digest for multi-timeframe packs:
  - a ranked item budget per timeframe;
  - a hard cap tested on the 3-timeframe BTC case (about 20k characters today);
- a performance pass: cache reports per (instrument, timeframe, last bar, config hash). The
  measured report time on 11.5k bars drops by at least a third;
- technical-analyst prompt and output checks:
  - setups are cited with their validation label;
  - a family is never called an edge unless it is "demonstrated" in the evidence;
- the trade plan shows (read-only) the validation of a setup matching the board's direction;
  sizing and the risk gate are unchanged;
- a before/after feature matrix and a consolidated README section;
- full regression (SQLite, PostgreSQL, frontend) and a browser check on Foolad, AAPL, BTC and
  EUR/USD.

### TA-7: Integration and hardening (2026-10-25)

**Built**
- **Bounded evidence digest** (`evidence.bound`): the technical pack body is capped at 11,500
  characters, which keeps the whole prompt under about 14,000.
  - Items are ranked by what they state. Secondary timeframes rank 2 lower.
  - The lowest ranks go first (latest first within a rank). Data quality, close, trend, the
    event study and setups are never dropped.
  - Ids are renumbered, and an "Omitted for length: N items ([tf] k, ...)" line is added to
    `missing`.
  - `EvidencePack.body()` / `size()` are shared with the runner's prompt builder.
- **Output checks** (`schemas._check_setups`, prompt `agents-v9`):
  - "edge"-type wording (proven/validated/demonstrated/statistically significant/reliable
    edge, signal or setup; "has an edge") is rejected unless a family is `demonstrated` in the
    evidence. Negated phrases pass.
  - An entry candidate that names a live setup must state its validation label.
  - The technical role prompt says setups, patterns, Elliott counts and confluence are not
    validated evidence.
- **Report cache:** in memory, 32 entries, 10-minute TTL.
  - Keyed on a hash of the bars, raw closes, the benchmark's bar count / last bar / close
    sum, instrument metadata, freshness, gaps, window, notional, config hash and the day.
  - Each call returns its own copy. Tests clear it automatically.
- NVI/PVI vectorized (output identical to the loop on a 500-bar comparison).
- **Trade plan:** a read-only `setup_evidence` block (live setups for the decided direction,
  family labels, a note that it changes nothing). It is shown in the plan panel. Sizing and
  the risk gate are unchanged.
- **Frontend tests:** `findBy` timeout raised to 3 s. Two of five full runs had timing failures
  on page-render tests under load; all later runs passed.

**Real data (dev DB, quiet machine)**

| | Pack before → after | Items dropped | Pack build (cold → warm) |
|---|---|---|---|
| Foolad | 13,109 → 13,137 | 1 | 1.76 s → 0.22 s |
| BTC/USDT (1d+4h+1h) | 20,937 → 13,490 | 31 (13 of them 1d) | 1.75 s → 0.21 s |
| EUR/USD | under cap | 0 | 1.47 s → 0.27 s |
| AAPL | 13,731 → 13,467 | 3 | 3.44 s → 0.64 s |

- `technical_report` on AAPL (11,554 bars): 2.19 s cold, 0.045-0.048 s cached.
- `/analysis/technical` endpoint, first → repeat: Foolad 2.2 → 0.50 s, BTC 1.1 → 0.15 s,
  EUR/USD 3.3 → 0.26 s, AAPL 4.8 → 0.68 s. The first calls ran while the test suite was
  running, so they are slower than normal.
- The cold report time itself did not drop by a third. Only repeated calls are faster.
- Browser: Foolad, BTC, EUR/USD and AAPL pages render the setups/validation box; all API
  calls returned 200.
- **Environment issue:** Docker Desktop stopped mid-session. It was restarted
  (`docker compose up -d --wait db`) before the browser checks.

**Tests (executed 2026-10-25)**
- Backend: 348 passed, 5 skipped, on PostgreSQL and on SQLite (sequential runs).
- New in `tests/test_ta_integration.py` (6 tests):
  - budget ranking, essentials kept, renumbering, omission note;
  - a 1d+4h+1h synthetic pack under 14,000 characters with every timeframe's trend;
  - edge wording rejected without a demonstrated family, allowed when negated or when one is
    demonstrated;
  - a setup label required in entries;
  - cache hit, copy, config miss and new-bar miss;
  - plan `setup_evidence` present, read-only, and not a risk check.
- Changed: the TA-5 integration test now accepts the cycles item being dropped under the
  budget, when the omission is recorded.
- Frontend: 41 passed (1 new); `tsc` clean; ruff clean.

**Before / after (technical analyst)**

| Area | Before (2026-10-24 audit) | After TA-7 |
|---|---|---|
| Data quality | OHLC checks, gaps, freshness | + valid/degraded/insufficient/invalid state, spikes, stale runs, units, market rules |
| Timeframes | 1d/4h/1h stored | + weekly/monthly from completed daily bars, MTF matrix with conflicts |
| Indicators | 11 core | 60+ by family, no-look-ahead tests |
| Structure / levels | pivot clusters, breakouts | + confirmed/provisional swings, BOS/CHOCH, multi-source zones with history, regime |
| Volume | OBV, relative volume | + volume-flow family, anchored VWAP, estimated profile, tradability; order flow unavailable |
| Patterns | none | candles, chart patterns, gaps, Fibonacci confluence, divergence |
| Advanced | none | Elliott candidates (rules enforced, never definitive), cycles/seasonality, relative strength; breadth unavailable |
| Validation | strategy backtests only | event study per signal family with costs, Holm, CIs, stability, regimes, labels; runtime look-ahead check |
| Setups / confluence | none | candidate setups with invalidation, targets, R:R after costs, expiry; confluence by family group |
| LLM boundary | evidence ids + number checks | + bounded digest, edge-claim and setup-label checks |
| Speed | recomputed per call | cached per identical input |

**Limitations**
- The cache is per process and in memory. A restart or another worker recomputes.
- Benchmark changes are detected by bar count, last bar and close sum. A corporate action that
  changes only the benchmark's adjustment waits for the 10-minute TTL.
- The edge check is a wording rule. It catches common phrasings, not every paraphrase.
- The budget drops whole items. On BTC, 13 daily items (including VWAP, profile, patterns and
  Fibonacci) are left out of the LLM pack, though still in the app.
- Earlier limits remain:
  - setup stops and targets are not simulated;
  - Holm covers one series;
  - survivorship bias is stated, not corrected;
  - breadth, order flow and sectors are unavailable.

The technical analyst upgrade (TA-1 to TA-7) is complete.

## Quantitative engine upgrade: derivatives, volatility, portfolio, risk (started 2026-10-25)

Goal: complete the quantitative analyst with derivatives pricing, volatility analytics,
portfolio construction and nonlinear risk, all computed in code; the LLM only interprets.
Model choice is contract-aware and returns `unavailable` / `analysis_incomplete` instead of a
number when inputs or assumptions do not support one.

Plan approved 2026-10-25 with defaults:
- TSE/IFB options first (the only options data reachable without VPN);
- IRR rates from treasury bills plus a labelled user override;
- statsmodels and arch added;
- crypto options blocked until a proxy is set.

**Discovery (2026-10-25)**
- Every existing calculation is deterministic. No numeric result comes from an LLM; analyst
  outputs are checked against the evidence numbers.
- **Reachable data:**
  - TSETMC option market watch: authoritative contract fields, five-level depth, open
    interest;
  - TSETMC treasury bills;
  - FRED CSV;
  - KuCoin Futures funding history.
- **Blocked or unofficial:** Deribit (HTTP 403 from this network); Yahoo options (crumb,
  unofficial).
- **Missing everywhere:** historical option quotes. Only daily closes of option instruments
  exist on TSETMC, plus forward snapshots stored from now on.

**Feature inventory (before Q-1)**

| Capability | Status | Notes |
|---|---|---|
| Return distribution, Sharpe CI, drawdown, VaR/ES (historical) | IMPLEMENTED_AND_TESTED | `quant/stats.py` |
| Autocorrelation, seasonality | IMPLEMENTED_AND_TESTED | technical cycles module (TA-5) |
| Stationarity, structural breaks | MISSING | statsmodels approved |
| EWMA, GARCH(1,1) volatility | IMPLEMENTED_AND_TESTED | band-breach calibration only |
| GJR/EGARCH, HAR-RV, QLIKE / out-of-sample vol evaluation | MISSING | arch approved |
| ARIMA, regression, ML forecasting | MISSING | |
| Forecast evaluation | PARTIALLY_IMPLEMENTED | Kronos walk-forward track record |
| Factors, cross-sectional ranking | BLOCKED_BY_DATA | bars are fetched per instrument, no full-universe history |
| Regime detection, event studies | IMPLEMENTED_AND_TESTED | TA-2 regimes, TA-6 event studies, conditional studies |
| Cointegration, relative value | MISSING | |
| Portfolio optimization | MISSING | only a correlation matrix endpoint |
| Single-instrument backtests, costs, walk-forward, deflated Sharpe | IMPLEMENTED_AND_TESTED | `quant/backtest.py` |
| Experiment tracking | PARTIALLY_IMPLEMENTED | backtest runs stored with inputs and code version |
| Model monitoring | PARTIALLY_IMPLEMENTED | Kronos track record only |
| Instrument ids, units, tick/lot | IMPLEMENTED_AND_TESTED | |
| Underlying link, multiplier, strike, expiry, right, exercise, settlement | MISSING | → Q-1 |
| Dividends | PARTIALLY_IMPLEMENTED | observed (Yahoo, TSE adjustments); no forward dividends |
| Rate curves | MISSING | → Q-1 |
| Funding rates | PARTIALLY_IMPLEMENTED | constant cost assumption; history reachable |
| Bid/ask quotes and quote checks | MISSING | → Q-1 (options) |
| BSM, Greeks, IV, parity, bounds | MISSING | → Q-2 |
| Smiles, term structure, surfaces, arbitrage checks | MISSING | → Q-3; TSE chains are thin |
| Black-76 | NOT_APPLICABLE | no options on futures in reachable data; implemented and tested in Q-4 (calculator, selection) |
| Trees, American exercise, Monte Carlo | MISSING | → Q-4 |
| Heston, SABR, local volatility | BLOCKED_BY_DATA | chains too thin to calibrate; deferred |
| Option strategy payoffs, Greek aggregation | MISSING | → Q-5 |
| Delta-hedged and volatility-premium research | BLOCKED_BY_DATA | needs a quote history; stored snapshots start now |
| Perpetual funding, basis, open interest | PARTIALLY_IMPLEMENTED | → Q-6 |
| Dated futures, forward curves | BLOCKED_BY_DATA | Yahoo continuous futures only |
| Swaps | NOT_APPLICABLE | no data or contracts |
| Stress tests, nonlinear portfolio risk | MISSING | → Q-7 |
| Risk gate (linear, single position) | IMPLEMENTED_AND_TESTED | |
| Crypto options | BLOCKED_BY_DATA | Deribit 403 without proxy |

**Milestones**
- Q-1: instrument and contract terms, TSE option sync with quote checks, rate curves, result
  schema.
- Q-2: Black-Scholes-Merton with bounds, parity, analytic and finite-difference Greeks, the IV
  solver and contract-aware model selection.
- Q-3: realized and implied volatility history, IV rank/percentile, smile, term structure,
  SVI fit with arbitrage checks.
- Q-4: Black-76, binomial/trinomial trees with American exercise and discrete dividends, Monte
  Carlo with variance reduction.
- Q-5: strategy payoff engine, multi-leg Greeks, scenario grids, TSE constraints.
- Q-6: GJR/EGARCH/HAR forecasts with QLIKE; perpetual funding, basis and open interest.
- Q-7: portfolio construction, stress tests, full-repricing risk into the risk gate.
- Q-8: stationarity/breaks, ARIMA and cointegration baselines, experiment tracking,
  integration into the quant analyst, docs and the final feature matrix.

### Q-1: Derivatives foundation (2026-10-25)

**Built**
- **Migration 0014:**
  - instrument columns `underlying_id`, `contract_multiplier`, `strike`, `expiry_date`,
    `option_right`, `exercise_style`, `settlement`, `terms_source`;
  - instrument type `option`;
  - tables `quote_snapshots` and `rate_points`.
- `app/derivatives/results.py`: `Result` with status valid / indicative / unavailable /
  analysis_incomplete (it can only be degraded), inputs with provenance, checks, assumptions
  and alternatives.
- `app/derivatives/tse_options.py`:
  - **Terms:** from the TSETMC option market watch fields, cross-checked against the Persian
    contract name (4- and 2-digit Solar years); mismatches are skipped.
  - **Links:** underlyings by exchange code; contracts whose underlying is not stored are
    skipped and counted.
  - **Lifecycle:** contracts no longer listed are deactivated.
  - **Snapshots:** one per contract per sync, at retrieval time.
- `app/derivatives/quotes.py`: quote checks (see README) and a session-hours check.
  Staleness is judged at use time.
- `app/derivatives/rates.py`:
  - treasury-bill zero rates (maturity from both official names, which must agree; midpoint
    or close basis; bid and ask rates kept);
  - the FRED CMT proxy curve;
  - a user override;
  - interpolation in log discount factor;
  - point-in-time curve loading that never substitutes another curve.
- **API:** `POST /api/derivatives/tse/sync`, `GET /api/instruments/{id}/options`,
  `POST /api/rates/sync`, `GET /api/rates/{ccy}`, `PUT|DELETE /api/rates/{ccy}/user`.
- **Dependencies:** statsmodels 0.15.0 and arch 8.0.0 (used from Q-6).

**Real data (dev DB, 2026-10-25, outside session hours)**
- **TSE/IFB options:** 1,470 rows → 1,580 contracts stored.
  - Skipped: 140 contract sides whose underlying (شپنا) is not synced; 1,220 listed in both
    feed sections.
- **Quote flags across those contracts:**
  - no ask 1,023; no bid 551; no trade 1,103;
  - minimum-price quotes 821; wide spread 257; locked 4;
  - above the upper bound 4 (placeholder offers, e.g. a put ask of 17,000 on a strike of
    11,000).
  - Most contracts are illiquid; only a minority have a two-sided quote.
- The first run skipped 652 contract sides as "terms mismatch". All were names with a
  two-digit Solar year (`05/09/11`); that format is now parsed and still cross-checked.
- **IRR-TBILL:** 15 bills, maturities from 15 days to 2.8 years. Annual effective rates were
  31.3% (15 days) and 39.7-44.7% beyond, i.e. 27-37% continuously compounded.
- **USD-CMT:** 7 points dated 2026-10-22, 4.11%-4.96%.

**Tests (executed 2026-10-25)**
- Backend: 357 passed, 5 skipped, on SQLite and on PostgreSQL (sequential runs); ruff clean.
- Frontend: not changed in Q-1 (no run needed).
- New in `tests/test_derivatives_foundation.py` (9 tests):
  - contract name parsing and term cross-checks;
  - every quote flag; session hours; status degradation;
  - sync links, terms, snapshots and deactivation;
  - point-in-time chains (earlier and later `as_of`);
  - hand-computed treasury-bill rates with every skip reason;
  - FRED parsing and conversion;
  - curve interpolation, extrapolation flags, point-in-time loading, user override not
    substituted;
  - the rates API.

**Limitations**
- Exercise style is from a 2016 secondary source; settlement is unknown. Q-2 valuations of
  TSE options will be at most `indicative` until the contract specification is verified.
- TSETMC gives no per-quote timestamp. Snapshots taken outside session hours show the last
  session and are flagged.
- Treasury-bill maturities come from instrument names (two names must agree). The face value
  is the 1,000,000 IRR market convention, not a feed field.
- USD-CMT uses par yields as zero rates (approximation, labelled). FRED publishes with a lag
  of about 3 days.
- Snapshots are taken only when a sync is triggered (no scheduler yet), so the quote history
  starts now.
- Pre-existing: `alembic check` reports a naming drift on `forecast_cache`'s unique
  constraint (from migration 0012); 0014 adds none.
- `pip-audit`: certifi 2026.7.22 has PYSEC-2026-4320, fixed in 2026.10.19. Not upgraded
  without approval.

**Q-2 acceptance criteria (as set after Q-1):**
- BSM price for European calls and puts with a continuous dividend yield. A stable normal CDF
  (`scipy.special.ndtr`) and explicit handling of T → 0, σ → 0, deep ITM/OTM and invalid
  inputs (no NaN or inf).
- Outputs: intrinsic and time value, bounds, assumptions, inputs with provenance, status and
  model version.
- Put-call parity checks on model prices and on market quotes, after spreads and costs.
- Analytic Greeks: delta, gamma, vega, theta and rho, plus vanna, volga, charm, speed, zomma
  and color. Documented units (vega per 1 vol point, theta per calendar day). Validated
  against finite differences across moneyness, maturity, volatility, rates and dividends.
- IV solver: bounds check first, Brent bracket with safeguarded Newton, status, residual and
  iterations, no IV when no solution exists; IV from bid, ask and mid.
- Contract-aware model selection: deterministic, rejects BSM for American or
  futures-underlying contracts, and returns `unavailable` when inputs are missing, stale or
  inconsistent.
- Known-value tests (Hull/Haug cases), IV recovery tests, and a real-data run on TSE chains.

### Q-2: Black-Scholes-Merton core (2026-10-25)

**Built**
- `derivatives/bsm.py`:
  - **Price:** with `scipy.special.ndtr`, input validation with plausibility limits
    (|r|, |q| <= 5; sigma <= 10; T <= 100 years), and explicit expired and zero-volatility
    regimes. Results are clamped into the bounds against tail rounding.
  - **Bounds and parity:** no-arbitrage bounds and the parity gap.
  - **Greeks:** delta, gamma, vega, theta, rho, epsilon, vanna, volga, charm, speed, zomma,
    color, veta and vera, with documented units. They are None (not zero) where undefined.
- `derivatives/iv.py`:
  - checks the bounds first;
  - returns `no_extrinsic_value` when the price equals the lower bound;
  - solves with Brent on [1e-4, 10] (xtol 1e-10);
  - reports a status for each failure (invalid, expired, below/above bound, below/above the
    volatility range, not converged), plus iterations, the residual and
    `implausible_level` / `low_vega` flags.
- `derivatives/selection.py`: the deterministic rules of the model-selection requirement,
  with rejected models and alternatives in the output.
- `derivatives/valuation.py`:
  - **Inputs:** point-in-time (latest snapshot at or before `as_of`); T to the 12:30 Tehran
    close on expiry, ACT/365F; the curve's zero rate at T; q = 0 disclosed as a convention.
  - **IVs:** from bid, ask and midpoint, and from the last trade only if the contract traded.
  - **Greeks:** at the midpoint IV or a supplied sigma, per unit and per contract.
  - **Checks:** ask against the lower bound and bid against the upper bound; a warning when
    the underlying's last daily bar was locked at one price.
  - **Chain:** parity per strike against bid/ask ranges widened by the underlying's preset
    round-trip cost, the implied rate from midpoints, and ATM IV per expiry.
- **API:** `GET /api/instruments/{id}/options/valuation` (chain or contract),
  `POST /api/derivatives/bsm` (calculator).
- **Quant evidence:** one compact options item for underlyings with stored options. It is
  also emitted when no daily bars are stored.

**Real data (dev DB, snapshot 2026-10-25 outside session hours)**
- 26 underlyings, 1,580 live contracts, valued in 2.5 s. **All `indicative`**: exercise style
  unverified, settlement unknown, q = 0, and short expiries extrapolate the rate curve.
- **Midpoint IV:**
  - converged for 386;
  - below the no-arbitrage lower bound for 101 (mostly deep in-the-money calls);
  - above the upper bound or the volatility range for 4;
  - the rest have no two-sided quote.
- **ATM midpoint IV:** median 78%, range 24-173% across 45 expiries.
- **Put-call parity:** 62 of 96 two-sided pairs are consistent within spreads and
  underlying costs; 34 are not.
  - Example: تاصیکو's two pairs imply rates of −256% and −47%.
  - Likely causes: underlying last trades that are not tradable (limit queues),
    non-simultaneous quotes, and treasury-bill rates differing from traders' financing
    costs. They are reported as data findings, not arbitrage.
- **Fixed during the build:**
  - `brentq` rejected the relative tolerance (4×2.2e-16 is below its 4·eps minimum), so
    every solve failed. Caught by the recovery grid before any real-data use.
  - Options evidence was skipped for underlyings without daily bars.

**Tests (executed 2026-10-25)**
- Backend: 440 passed, 5 skipped, on SQLite and on PostgreSQL (sequential runs); ruff clean.
- Frontend: not changed in Q-2.
- New in `tests/test_derivatives_pricing.py` (83 tests, 72 of them the parametrized Greek
  checks):
  - Hull and Haug known values; parity, bounds and finiteness over a 216-point grid (spot
    70-130, T 0.02-3 years, r 0/30%, q 0/5%, sigma 5-120%);
  - monotonicity in spot, strike, vol, rate and dividend, plus a deep in-the-money put that
    loses value with time (so time monotonicity is not imposed);
  - degenerate and invalid inputs;
  - all 14 FD-checked Greeks on 72 grid points, plus theta;
  - IV recovery (error < 1e-7; every unsolved price has no time value) and every failure
    status;
  - model selection for European, unverified, American put/call, dividends, futures,
    unknown style, expired, missing terms and non-options;
  - valuation recovering a planted IV of 0.45 from synthetic quotes, with per-contract
    scaling and input provenance;
  - refusals without a curve, before the snapshot, after expiry, or without a user
    override;
  - the locked-underlying warning, a parity discrepancy, ATM selection, the API and
    calculator, and the quant-pack summary.

**Limitations**
- No TSE valuation can be `valid` until the contract specification (exercise style,
  settlement) is verified and a dividend source exists.
- Dividends: q = 0 for every underlying. TSE companies pay annual cash dividends after their
  AGMs; an expiry spanning an ex-date makes calls too expensive and puts too cheap.
- TSETMC quotes have no timestamps, so option and underlying prices may not be simultaneous.
- Option commissions are not modelled in the parity check (only the underlying's costs and
  the quoted spreads).
- No UI yet (planned with the smile/term-structure views in Q-3).

**Q-3 acceptance criteria (as set after Q-2):**
- Realized volatility (close-to-close, Parkinson, Yang-Zhang, reusing `indicators.py`) at
  horizons matched to each expiry.
- **IV history:**
  - from TSETMC daily closes of option instruments (labelled close-based, not quotes) and
    from stored snapshots;
  - IV rank = (IV − min) / (max − min) and IV percentile = share of days with a lower IV,
    with lookback and missing-data rules documented and kept distinct.
- **Smile by forward moneyness ln(K/F) and by delta:** skew slope, curvature, risk-reversal
  and butterfly where both wings exist.
- **Term structure:** ATM IV across expiries, slope, front-back spread, using actual time to
  each expiry.
- **SVI fit per expiry:**
  - minimum-coverage rules, outlier detection, residuals;
  - butterfly (density) and calendar (total variance) arbitrage checks;
  - extrapolation warnings;
  - raw quotes never overwritten.
- A UI: chain table with IVs and flags, a smile chart and a term-structure chart.
- Real-data run on TSE chains, recording how many expiries meet the coverage rules.

### Q-3: Volatility analytics (2026-10-25)

**Built**
- `derivatives/volatility.py`:
  - **Realized volatility:** close-to-close, Parkinson and Yang-Zhang over trading days
    matched to each expiry (minimum 10), with the share of single-price bars.
  - **Close-based IV history:**
    - per traded option-day, against the same-day underlying close and that day's curve (at
      most 7 days old);
    - days before the underlying's last price adjustment are excluded;
    - the daily series is the nearest-ATM contract of the nearest expiry with at least 7 days
      left (varying tenor).
  - **IV statistics:** rank and percentile, with their definitions in the output.
  - **Smiles:**
    - out-of-the-money side per strike; forward moneyness;
    - quality rule: both bid and ask IVs converge, within 25 vol points;
    - ATM IV by interpolation, OLS skew, quadratic curvature, 25-delta RR/BF in delta space.
  - **Term structure:** shape, slope, front-back spread and the total-variance (calendar)
    condition.
- `derivatives/svi.py`:
  - raw SVI on total variance; bounded least squares from 6 deterministic starts;
  - one outlier pass;
  - coverage rule (at least 5 strikes on both sides of the forward);
  - Gatheral's g(k) butterfly check and a calendar check across fitted expiries;
  - statuses fitted / rejected / not_fitted / failed.
- `rates.bill_history`: past IRR-TBILL curves from the daily official closes of
  currently-listed bills.
  - At least 3 bills per day; stored days are not overwritten.
  - Survivorship gap recorded: bills matured since are missing.
- `derivatives/history.py`: refreshes the underlying's daily bars, every live contract's daily
  bars and the past curves. `POST /api/instruments/{id}/options/history`.
- `GET /api/instruments/{id}/options/volatility`: report per underlying, point-in-time on
  `as_of`.
- **Quant evidence:**
  - a second options line: nearest usable smile, matched realized vol, skew, SVI status
    counts, term shape, IV rank/percentile;
  - the chain line no longer quotes unfiltered ATM IVs, so the pack carries one ATM figure.
- **UI:** `OptionsPanel` on TSE/IFB underlyings: expiry table, smile and term-structure SVG
  charts (no new dependency), IV history line, collapsible chain with quotes, IVs and flags,
  sync and history buttons.

**Real data (dev DB, 2026-10-25)**
- **All 26 underlyings, 62 expiries** (about 2 s per underlying):
  - SVI: 8 fitted (RMSE 0.5-4.2 vol points, no butterfly arbitrage), 6 rejected (poor fit,
    butterfly arbitrage), 46 not fitted (too few quality strikes), 2 failed;
  - 25-delta RR/BF computable for 9 expiries;
  - strikes excluded from smiles: 1,173 without a midpoint IV, 57 with a one-sided IV, 120
    with an IV spread above 25 points;
  - term structure: 8 upward, 6 inverted, 12 with fewer than two usable expiries.
- **تاصیکو history load:** 88 contracts and 533 option bars in 121 s.
  - 3,425 past curve points over 582 days (104 days skipped with fewer than 3 bills).
  - IV history: 539 points, 25 days. 129 points before the 2026-09-14 adjustment were
    excluded; 76 trades were below the no-arbitrage bound.
- **خودرو (through the UI):**
  - 31- and 66-day smiles fitted (2.2 vol points); the 3-day smile rejected;
  - realized 31-37% vs ATM IV 53-80%;
  - IV history 58 days, current 47.9%, rank 0.08, percentile 0.02.
- **Fixed after seeing real output:**
  - SVI fits with 66-point errors or butterfly arbitrage were labelled "fitted"; that status
    now requires a good, arbitrage-free fit;
  - smiles built from ultra-wide midpoints, hence the quality rule;
  - the panel labelled the valuation time "Snapshot … UTC" while it was Tehran time;
  - two different ATM IVs in the evidence pack;
  - the price chart was not refreshed after a history load.

**Tests (executed 2026-10-25)**
- Backend: 450 passed, 5 skipped, on SQLite and on PostgreSQL (sequential runs); ruff clean.
- New in `tests/test_derivatives_volatility.py` (10 tests):
  - realized vol recovering a planted sigma;
  - IV rank vs percentile;
  - smile slope, ATM, OTM choice, RR/BF (zero for a flat smile), and the quality filter;
  - term structure and calendar violations;
  - SVI parameter recovery, outlier drop without altering quotes, coverage, and rejection of
    the Gatheral-Jacquier butterfly-arbitrage example;
  - the SVI calendar check;
  - historical bill curves (skips stored days and thin days);
  - IV history recovering 4 planted IVs point-in-time, with curve availability and the
    corporate-action exclusion;
  - the report and API; the history refresh with a stub adapter.
- Frontend: 43 passed (2 new, options panel); `tsc` clean; build OK.
- Checked in the browser on خودرو, including the history load.

**Limitations**
- **Thin TSE chains:** most expiries have too few quality strikes for a smile fit, and
  after-hours snapshots have the widest spreads.
- **IV history is close-based:** last trades of illiquid contracts against the underlying's
  last trade, with tenor varying day to day. It is not a constant-maturity series and not a
  quote history.
- **Survivorship:** expired contracts and matured bills are missing from history, so earlier
  periods are thinner.
- **IV-RV comparisons:** these are descriptive. Realized volatility is not a forecast
  (forecasting is Q-6).
- **Speed:** the volatility report recomputes everything per call (about 2 s); history loading
  takes about 1 s per contract.

**Q-4 acceptance criteria (as set after Q-3):**
- Black-76 for options on futures/forwards: known values, put-call parity on forwards.
- Cox-Ross-Rubinstein binomial and a trinomial tree:
  - European values converging to BSM as steps grow (with the error reported);
  - American exercise with the early-exercise boundary;
  - known discrete cash dividends (escrowed model);
  - known American put values (e.g. Haug).
- Monte Carlo (seeded):
  - standard errors and 95% CIs;
  - antithetic and control variates (BSM as control) with measured variance reduction;
  - Asian and barrier payoffs as research tools only (no such contracts are listed).
- Model selection extended:
  - American contracts → tree (indicative or valid by the same rules);
  - futures underlyings → Black-76;
  - recorded model, steps, convergence and alternatives.
- Tests for every engine; a real-data comparison of tree vs BSM on TSE contracts (identical
  for European exercise, as a consistency check).

### Q-4: Alternative pricing models (2026-10-25)

**Built**
- `derivatives/black76.py`: Black-76 as BSM with q = r. Rho is taken with F held fixed
  (-T V); parity on forwards.
- `derivatives/trees.py`: CRR and trinomial lattices.
  - European or American; known cash dividends with the escrowed model.
  - Probabilities outside [0, 1] are refused, not clipped.
  - Early-exercise boundary per time step.
  - Greeks: delta, gamma and theta from the nodes; vega and rho by bump-and-reprice.
  - Error estimates: European lattice vs BSM on the escrowed spot, change from steps/2, and
    the control-variate price.
  - `value()` gives the bare lattice value for solvers.
- `iv.implied_vol_lattice`: American IV.
  - Brent on a 200-step CRR lattice.
  - Lower bound: max(intrinsic, European bound).
  - Minimum volatility tied to the lattice's drift condition.
- `derivatives/montecarlo.py`: seeded GBM with exact log increments.
  - **Payoffs:** European, discrete arithmetic Asian, barrier (in/out, up/down). An optional
    Broadie-Glasserman-Kou shift imitates continuous monitoring.
  - **Variance reduction:** antithetic and control variates. The controls are the discounted
    terminal price, the closed-form geometric Asian, and vanilla BSM for barriers.
  - **Reporting:** SE, 95% CI, the plain estimator from the same draws, the measured
    variance-reduction factor, and work limits.
- **Model selection:**
  - futures underlying: Black-76 (European) or a CRR lattice with q = r (American);
  - American spot options: a CRR lattice, except calls with no dividend expected (BSM);
  - unknown exercise style: still `unavailable`.
  - Each selection records `carry`, rejected models and alternatives.
- **Valuation:**
  - uses the selected engine for IVs, value and Greeks;
  - lattice results include steps, convergence, error estimate and boundary;
  - contracts whose exercise style is unverified (all TSE) get `exercise_sensitivity`: the
    value if American.
- **API:** `POST /api/derivatives/black76`, `/derivatives/lattice`, `/derivatives/montecarlo`.
- **Quant evidence:** the options line names the models used and the median and maximum
  American premium of puts.
- **UI:** an "if American" column in the chain table.

**Real data (dev DB, 2026-10-25)**
- 1,580 live TSE contracts, all valued with BSM (European, unverified); 384 have a midpoint
  IV. The 26 chains, including the American sensitivity, take 7.7 s.
- **500-step CRR lattice vs BSM at the midpoint IV:**
  - median relative difference 2.7e-4;
  - worst 1.5% (0.09 IRR on a 6-IRR option, inside its reported error estimate).
- **American sensitivity:**
  - all 98 puts with an IV would be worth more if American: median 1.6% of value, maximum
    70%;
  - the maximum is the deep in-the-money put طملت1023: midpoint 133.5 IRR, American value
    227 IRR;
  - calls 0, as expected with q = 0.
  - With IRR rates near 30%, whether TSE options are European therefore matters for puts.
    It needs confirming against the TSE contract specification.

**Tests (executed 2026-10-25)**
- Backend: 466 passed, 5 skipped, on SQLite and on PostgreSQL (sequential runs); ruff clean.
- Frontend: 43 passed; `tsc` clean; build OK.
- New in `tests/test_derivatives_models.py` (16 tests):
  - Black-76: the Haug (1.7011) and Hull (1.12) values, parity, rho = -T V, delta vs finite
    differences, IV through q = r.
  - American puts vs Longstaff & Schwartz (2001) Table 1, for 7 cases. The published values
    are 3-decimal finite-difference results, so the tolerance is 0.01. CRR and trinomial must
    agree to 0.002; both run about 0.006-0.008 above the table.
  - Lattices: first-order convergence to BSM; lattice Greeks vs BSM; the American call with
    and without a cash dividend (exercise only just before the ex-date); invalid inputs.
  - The American IV round trip and its bound statuses.
  - Monte Carlo: reproducibility and CIs covering BSM; variance-reduction ordering; the
    geometric Asian closed form; Asian control variate vs a plain run.
  - Barriers: in + out = vanilla, and the continuous down-and-out closed form vs a BGK-shifted
    run.
  - Valuation with the selected engine (American lattice, Black-76 on a futures underlying)
    and the American sensitivity in the chain.
  - Calculator endpoints.
- Checked in the browser on وبملت (the "if
  American" column).

**Limitations**
- **Exercise style:** TSE contracts remain European by an unverified source. The American
  value is shown beside the value, never instead of it.
- **Dividends:** no forecast source, so q = 0, and lattices use only dividends the caller
  supplies.
- **Lattice Greeks:** bump-based vega and rho include lattice noise. American IV uses 200
  steps (tolerance 1e-6, plus lattice error).
- **Model scope:** Monte Carlo assumes GBM with constant parameters. No local or stochastic
  volatility models: TSE chains are too thin to calibrate them.
- **No live futures options:** Black-76 is reachable only through the calculator and tests.

**Q-5 acceptance criteria (as set after Q-4):**
- A strategy engine for multi-leg positions (options, underlying, cash):
  - payoff at expiry and value before expiry on a price grid;
  - breakevens, maximum profit and loss (or unbounded), and net premium using executable
    prices (buy at ask, sell at bid) with costs.
- Templates: covered call, protective put, verticals, straddle/strangle, butterfly, condor and
  calendar, with leg validation (same underlying, expiry and multiplier rules).
- Aggregated Greeks per strategy (per contract and in IRR), from each leg's selected model.
- Scenario grid of spot x volatility x time with full repricing.
- TSE constraints:
  - contract multiplier, lot size and price limits;
  - missing quotes make the strategy `indicative` or `unavailable`, never priced at the
    midpoint silently.
- An API, a strategy panel in the UI, tests with known payoffs, and a real-data run on TSE
  chains.

### Q-5: Option strategies (2026-10-25)

**Discovery:** TSETMC's instrument info publishes today's price band (`staticThreshold`):
- وبملت: 1,434-1,522, about ±3%;
- its options: 1-100,000 IRR, effectively unbounded.

No minimum or maximum order size is published, so only whole contracts are enforced.

**Built**
- `derivatives/strategies.py` (pure engine):
  - legs: option, underlying, cash, with signed quantities;
  - 14 templates, reversible;
  - **expiry profile:** exact for one expiry (kinks at the strikes, slope beyond the highest
    strike for unbounded cases); for calendars, numeric and labelled model-dependent;
  - **Greeks:** position Greeks from each leg's model, in units and in currency;
  - **scenarios:** spot shocks x volatility shifts x days, with full repricing; legs past
    expiry settle at intrinsic value;
  - a P&L chart at expiry and today.
- `derivatives/strategy_market.py` (stored contracts):
  - **entry prices:** executable (ask/bid) or labelled midpoints; a missing side or an
    expiring leg makes the strategy `unavailable`;
  - **legs:** each leg's selected model, midpoint IV, rate and carry;
  - **size and costs:** size vs displayed best quantity; underlying cost preset; optional
    option fee;
  - **TSE rules:** no short stock;
  - **daily bands:** fetched on request; entry within the band, the underlying at its limit,
    sessions needed per scenario shock.
  - Status is the worst leg status, capped at `indicative` by midpoint prices or unmodelled
    option fees.
  - Short legs carry the early-assignment warning when the American premium is positive.
- **API:** `GET /api/strategies/templates`, `POST /api/strategies/analyze`,
  `POST /api/instruments/{id}/strategies`.
- **UI:** a `StrategyPanel` with template, expiry, strike, quantity, direction, price basis and
  fee inputs. It shows:
  - legs, premium and limits, breakevens;
  - the P&L chart, position Greeks and the scenario table (with sessions at the band);
  - warnings and assumptions.

**Real data (dev DB, 2026-10-25)**
- **Sweep:** 10 templates near the money at the nearest expiry, over all 26 underlyings
  (14 s), at executable prices.
- **Priceable underlyings, of 26:**
  - long call 19, long put 8;
  - bull call spread 18, bear put spread 9;
  - straddle 8, strangle 8, call butterfly 18, iron condor 9;
  - calendar 9 (7 others lack a second expiry or common strikes);
  - covered call 23.
- **Why legs failed:** no ask to buy 132, no bid to sell 24, expiring at the valuation time 19.
  Puts are much harder to buy than calls.
- **Spread cost:** executable straddles cost a median 4.8% more than at midpoints, and up to
  24%.
- **وبملت iron condor (UI):** 1,400/1,500/1,600/1,700 for a 60,000 IRR credit; maximum loss
  40,000; breakevens 1,440 and 1,660. A ±30% move needs 9-13 sessions at the band.
- **Fixed after the real-data run:** a leg expiring at the valuation time crashed the market
  layer; it now blocks the strategy with the valuation's reason.

**Tests (executed 2026-10-25)**
- Backend: 475 passed, 5 skipped, on SQLite and on PostgreSQL (sequential runs); ruff clean.
- Frontend: 44 passed; `tsc` clean; build OK.
- New in `tests/test_strategies.py` (9 tests):
  - exact breakevens and limits of verticals, iron condor and butterfly;
  - unbounded long call and short straddle; covered call, protective put, cash accrual;
  - the model-dependent calendar against BSM;
  - template construction and validation;
  - Greek aggregation vs BSM; scenario repricing (entry at model = 0 P&L; the expiry row vs
    BSM; vega sign);
  - executable vs midpoint entry and disclosed status;
  - a missing ask, an expiring leg, size warnings, covered-call sizing and fees, short stock
    refused, a missing contract, a foreign instrument;
  - daily-band session counts, out-of-band entries, the underlying at its limit, an
    unreachable source;
  - the API.
- Frontend (1 new test, the strategy panel): defaults around the spot, the request sent, and
  the rendered analysis.

**Limitations**
- **Not modelled:** option commissions without a verified schedule, short-option collateral
  (margin), and exit/exercise/settlement costs.
- **Vol is flat per leg:** values before expiry hold each leg's midpoint IV, so there are no
  smile dynamics when spot moves.
- **Underlying price:** last trade plus cost preset (no stored bid/ask).
- **Daily bands:** fetched live for today only; past bands are not stored.
- **Quotes:** from the latest snapshot. After-hours snapshots have the widest spreads and the
  most missing sides.

**Q-6 acceptance criteria (as set after Q-5):**
- Volatility forecasts with `arch`:
  - GARCH(1,1), GJR-GARCH and EGARCH;
  - HAR-RV on daily realized measures;
  - an EWMA baseline.
- Forecast evaluation:
  - rolling out-of-sample QLIKE and MSE against realized variance;
  - the Diebold-Mariano test vs EWMA;
  - parameter stability and convergence reported, with a fallback to EWMA when a fit fails.
- A forecast term structure matched to option expiries, compared with ATM IV (descriptive, no
  trade signal).
- Perpetual futures (KuCoin):
  - funding history stored with timestamps;
  - annualised funding, basis vs spot, open interest where the API gives it;
  - funding cost of a held position replacing the constant assumption in backtests, when
    history exists.
- Quant evidence lines for both, tests (including a planted GARCH process recovered), and
  real-data runs.

### Q-6: Volatility forecasting and perpetual funding (2026-10-26)

**Discovery**
- **KuCoin Futures REST:** reachable keyless, but CCXT cannot load its markets here (the full
  contract list and the currency list time out). Funding, contract detail and klines are
  therefore called directly; spot candles too, for the basis.
  - Funding history is 8-hourly, in pages of 100.
  - Contract detail gives mark, index, open interest and the multiplier.
  - No open-interest history is published.
- **TSE adjusted daily series still contain unadjusted breaks.** وبملت's adjusted closes include
  -87% (2025-08-05) and -154% (2020-09-12) log returns; خودرو and others have them too. These
  made GARCH project 214% volatility and EGARCH reach a QLIKE of 214.
  - Fix in the variance models: on price-limited markets, returns beyond 20% are treated as
    data breaks.
  - The other statistics were fixed afterwards; see "Q-6 follow-up: TSE data breaks".

**Built**
- `quant/volforecast.py`:
  - **Models:** EWMA (0.94), GARCH(1,1), GJR-GARCH(1,1,1) and EGARCH(1,1,1) via `arch`
    (normal, constant mean, percent returns); HAR on Garman-Klass range variance with
    squared-return targets.
  - **Rolling test:** last 500 returns, refits every 21 on up to 1,500 returns. A failed or
    non-converged refit keeps the last good parameters, or EWMA; these are counted.
  - **Scoring:** QLIKE and MSE vs squared returns; Diebold-Mariano with a Newey-West variance
    vs EWMA. The preferred model must be significantly better than EWMA.
  - **Stability:** persistence range across refits.
  - **Term structure:** analytic for GARCH/GJR, seeded simulation for EGARCH, flat EWMA. A
    one-day forecast more than 3x from realized volatility is flagged implausible.
  - **Data quality:** data-break exclusion on price-limited markets; locked-session share.
- `GET /instruments/{id}/analysis/volatility-forecast`: evaluation, the term structure at
  1/5/21/63 sessions and each option expiry, ATM IV vs forecast. Cached 10 min.
- **Quant evidence:** a model-comparison line replaces the in-sample GARCH line when there are
  at least 600 returns; the old line remains for shorter series.
- **Perpetuals:**
  - a `funding_rates` table and `quote_snapshots.mark_price` (migration 0015);
  - `derivatives/perpetuals.py`: paged and incremental funding sync; contract snapshot (also
    stores the exchange multiplier); perpetual and spot daily bars; one retry; refresh steps
    fail independently;
  - a report with 7/30/90/365-day windows (sum paid by a long, annualized, positive share,
    min/max, completeness), gaps, interval, mark vs index, open interest in contracts and
    value, daily basis vs spot (with staleness);
  - quant evidence: a funding line.
- **Backtests:** per-bar settled funding (`open_j`, `open_j+1`] replaces the constant on
  covered bars; uncovered bars keep the constant. The coverage note is in the results.
- **UI:** `VolForecastPanel` (on request) and `PerpetualPanel`.

**Real data (dev DB, 2026-10-25/26)**
- **Model comparison on 12 stored series** (about 1.5 s each, 500 out-of-sample days):
  - **Significantly better than EWMA:** HAR for AAPL, SPY and SAP (DM p 0.006-0.03); GARCH
    variants also beat EWMA on AAPL and SPY.
  - **Not significantly better (EWMA kept):** gold, EUR/USD, BTC/USDT (GJR best, p 0.34), all
    TSE stocks (خودرو GARCH p 0.57; وبملت HAR p 0.53), USD/IRR and coin reference series.
  - **HAR is poor where the daily range is uninformative:** خودرو QLIKE 18.2 before break
    exclusion; GC=F 4.06.
- **وبملت after exclusion:** 13 data breaks excluded; 12.6% of recent sessions limit-locked;
  21-session forecast 34.4% annualized vs 35.9% realized.
- **خودرو options:** ATM IV 53-84% vs a 35% forecast at the two nearest expiries.
- **KuCoin BTC and ETH perpetuals** (365 days, 1,095 settlements each, no gaps):
  - BTC funding annualized 7.0% (7d), 5.4% (30d), 5.2% (90d), 1.3% (365d); positive in 90% of
    the last 90 days;
  - open interest 10.1M contracts, about $814M;
  - perpetual 3.6 bp below index; daily basis -5.4 bp, 90-day mean -4.2 bp;
  - ETH is similar (5.2-7.6%, $423M, basis -3.6 bp).
  - Positive funding while the perpetual trades below spot is consistent with the
    `dailyInterestRate` (0.0003) field KuCoin returns.
- **Fixed after the real-data run:**
  - TSE data breaks;
  - the funding interval was misread (µs timestamps);
  - the 365-day window was marked incomplete at the exact boundary;
  - the multiplier was missing;
  - stale spot bars for the basis;
  - an ETH read timeout aborted the whole refresh;
  - persistence 0.999 was displayed as 1;
  - option horizons used the 10-day minimum window of realized vol instead of the actual
    sessions to expiry.

**Tests (executed 2026-10-26)**
- Backend: 483 passed, 5 skipped, on SQLite and on PostgreSQL (sequential runs); ruff clean.
- Frontend: 46 passed; `tsc` clean; build OK.
- New in `tests/test_volforecast_funding.py` (8 tests):
  - planted GARCH(0.02, 0.08, 0.90) recovered (alpha, beta, persistence) and beating EWMA out
    of sample; the preference rule;
  - no look-ahead: a forecast at t is identical with or without later data;
  - seeded EGARCH reproducible; flat EWMA;
  - DM on known loss differences; short series; data-break exclusion only under price
    limits; HAR with OHLC;
  - **funding:** paged and incremental sync (300 settlements, 8h, then nothing new), the
    multiplier stored, window sums and annualization, completeness, mark vs index,
    open-interest value, basis, a non-perpetual refused, a failed step isolated;
  - **backtests:** history replaces the constant (longs pay, shorts receive, NaN bars use the
    constant);
  - the API (sync, report, 422s, cached forecast) and both evidence lines.
- Frontend (2 new tests): the model panel runs only on request and shows the comparison;
  the perpetual panel shows windows and basis points.

**Limitations**
- **Squared returns are a noisy target:** DM tests on 500 days have low power, so "not
  significantly better" is common and does not mean the models are equal.
- **HAR:** not intraday realized variance (no intraday data stored); it is weak where daily
  ranges are uninformative (TSE limit-locked days).
- **Distribution:** normal errors only (no Student-t).
- **TSE data breaks:** the 20% threshold catches large unadjusted events only; smaller ones
  remain.
- **Perpetuals:** KuCoin only, and open-interest history is forward-only. Funding statistics
  are past payments, not forecasts.
- **Backtest funding:** settlements are charged on the bar's notional at the open; intrabar
  position changes are not split.

### Q-6 follow-up: TSE data breaks (2026-10-26)

**Source**
- Adjustments come from TSETMC's reference price (`priceYesterday` vs the previous official
  close) and are confirmed by `GetPriceAdjustList` and `GetInstrumentShareChange`. An inferred
  re-basing across untraded sessions is applied only when a stored action explains it.
- **وبملت was a fetch gap:** TSETMC publishes 19 price adjustments and 12 share changes, but
  none were stored. Two adjustments on 2010-07-25 made the corporate-action upsert fail on
  PostgreSQL ("ON CONFLICT ... cannot affect row a second time").
  - Fix: same-day actions are merged into one chained record (`merge_same_day`).
  - After a re-sync, 10 of its 13 breaks became explained adjustments.
- **خودرو's breaks are truly absent at the source:** the stored actions match everything TSETMC
  publishes (price adjustments end in 2018). Its 12 remaining breaks are pre-2010 events and
  reopenings after long halts.

**Rule (one rule everywhere)**
- `qs.neutralize_breaks` applies on price-limited markets (`has_price_limits`): a
  close-to-close log move beyond ±20% is a data break.
  - It is excluded from return statistics, VaR/ES and the volatility models.
  - Earlier prices are rescaled in memory, so drawdowns, regimes and backtests see no gain or
    loss from it. Stored bars are never changed.
- Excluded dates are listed:
  - `analysis/quant` returns `data_breaks` with the rule and the dates, plus a warning; the risk
    panel shows them;
  - the evidence pack has a "Data breaks excluded" item;
  - backtest notes list them.

**Real data (dev DB, "Historical risk & return", daily, adjusted)**

| | وبملت before | after re-sync | after rule | خودرو before | after rule |
|---|---|---|---|---|---|
| Breaks excluded | 0 | 0 | 3 | 0 | 12 |
| Annual return | 1.8% | 45.8% | 47.7% | 19.9% | 19.1% |
| Volatility | 52.0% | 39.0% | 34.8% | 48.6% | 38.1% |
| Max drawdown | 96.6% | 58.5% | 46.9% | 88.8% | 79.1% |
| Excess kurtosis | 157 | 74 | 2.4 | 225 | 3.5 |
| Worst / best day | -78% / +55% | -34% / +55% | -14% / +17% | -38% / +101% | -18% / +18% |
| ES 99% | 16.6% | 7.3% | 6.1% | 9.9% | 7.5% |

- خودرو's remaining 79% drawdown (2020-07-27 to 2021-10-31) is real: raw closes fell from
  7,500 to 1,570 rials with no published action in between.

**Tests (executed 2026-10-26)**
- `test_data_breaks.py` (synthetic walk with a planted, unadjusted -60% break):
  - the break is listed and neutralized; the input is unchanged and later bars untouched;
  - the API, backtest and evidence all exclude it on TSE, and stored bars are unchanged;
  - crypto keeps the move;
  - same-day actions are chained, and the sync stores them (the PostgreSQL regression).
- `quantpanel.test.tsx`: the panel lists the excluded breaks.
- Backend: 488 passed, 5 skipped on SQLite and on PostgreSQL (`-p no:cacheprovider`). Ruff
  check is clean. `ruff format --check` flags only `0012_forecast_cache.py`, which was already
  unformatted on master.
- Frontend: vitest 48 passed; `tsc -b` clean. The panel was checked in the browser on خودرو.
- **Merged into master after Q-8 (2026-10-26):** applied as commit 1346f5c on top of
  Q-7 and Q-8; master's other price-limit checks now use `has_price_limits`.
  - Backend: 504 passed, 5 skipped on SQLite and on PostgreSQL; ruff clean.
  - Frontend: 51 passed; `tsc` clean; build OK.

**Q-7 acceptance criteria (as set after Q-6):**
- **Portfolio inputs:** aligned returns across venues and calendars (no forward-filled prices
  counted as returns), FX conversion to one currency, data breaks excluded as in Q-6.
- **Construction** (long-only by default; constraints are explicit):
  - equal weight, inverse volatility, minimum variance, risk parity, mean-variance with a
    shrunk covariance (Ledoit-Wolf);
  - out-of-sample comparison with rebalancing costs.
- **Risk:**
  - historical, parametric and filtered-historical VaR/ES, with backtests (Kupiec and
    Christoffersen);
  - stress tests on historical episodes and user shocks;
  - full repricing of option positions (Q-5 engine) inside portfolio scenarios.
- **Risk gate:** portfolio-level checks (concentration, VaR/ES limits, option Greeks) feeding
  the existing trade-plan risk gate, with limits set by the user (never assumed).
- An API, a UI page, tests (including known analytic portfolios) and real-data runs.

### Q-7: Portfolio construction and risk (2026-10-26)

**Built** (`app/portfolio/`)
- `data.py`: returns on each asset's own bars (never forward-filled into a return).
  - **Currency:** converted at the last FX fixing on or before each date, via EUR/USD (Yahoo)
    or USD/IRR (TGJU reference) and crosses through USD; USDT and USDC are treated as USD.
    Any other pair is refused.
  - **Data breaks:** TSE/IFB returns beyond 20% are excluded.
  - **Alignment:** by each instrument's own session (calendar, else exchange, else venue).
    Daily only when all assets share one session, otherwise weekly. Minimum 100 daily or 52
    weekly common returns.
- `construct.py`:
  - **Covariance:** Ledoit-Wolf shrinkage toward a scaled identity, intensity reported.
  - **Methods:** equal, inverse volatility, minimum variance, equal risk contribution, and
    mean-variance (only with the user's risk aversion). Long-only, fully invested, optional
    cap; an infeasible cap is refused.
  - **Diagnostics:** risk contributions.
  - **Out-of-sample backtest:** rolling re-estimation, weight drift, per-asset per-side costs
    and sales tax from the venue presets. Reports turnover, costs, return, volatility,
    Sharpe and drawdown; a failed rebalance keeps the previous weights and is counted.
- `risk.py`:
  - **VaR/ES:** historical, parametric (normal) and filtered historical (EWMA-standardized).
  - **Backtests:** Kupiec unconditional coverage, Christoffersen independence and conditional
    coverage.
  - **Stress:** worst non-overlapping windows at 1/4/13 periods; three dated episodes (GFC,
    COVID crash, FTX), evaluated only when the data covers them.
  - **Minimum samples:** 30 returns (60 for FHS); shorter samples are reported unavailable.
- `holdings.py`:
  - **Positions:** quantities, options included. Assets are marked at their last close;
    options at their quote midpoint (else model value), with their Q-2/Q-4 model and
    midpoint IV, each repriced from its own reference spot.
  - **Exposure:** values in the base currency, delta exposure, concentration by underlying
    (|net| share across names).
  - **Historical full repricing:** factors are local returns plus FX log returns; options are
    repriced one period closer to expiry at unchanged volatility. Reports VaR/ES, worst
    periods, the theta effect, episodes, and user shocks (per instrument, a shock on an
    option moves its underlying; option volatility; FX).
- **Risk gate:** optional `max_portfolio_var_pct`, `max_portfolio_es_pct` and
  `max_concentration_pct`, for the paper book in the plan's currency plus the new plan.
  - When none is set: one passing "portfolio limits" warning.
  - When set: an unmeasurable portfolio is vetoed. No limit is assumed.
- **API:** `POST /api/portfolio/construct`, `POST /api/portfolio/holdings`.
- **UI:** a Portfolio page (instrument picker, weights with risk shares, episodes,
  out-of-sample table with VaR/ES and backtests, holdings risk with shocks); the three limits
  on the Risk page.

**Real data (dev DB, 2026-10-26)**
- **US/EU: AAPL, SPY, SAP.DE, GC=F, EUR/USD** (weekly, 1,189 weeks from 2003; different
  sessions):
  - out of sample (2-year window, 4-week rebalance): equal weight 12.9% a year, 14.2% vol,
    Sharpe 0.93; risk parity 9.5% / 11.5% / 0.85; minimum variance 4.1% / 8.9% / 0.50;
  - mean-variance (risk aversion 5): 14.9% / 21.9%, with 24% turnover per rebalance and 2.5%
    total costs;
  - weekly historical 99% VaR: 16-24 exceptions vs 9.8 expected; Kupiec rejects every method
    except risk parity (p 0.07).
- **TSE: خودرو, فولاد, وبملت, تاصیکو** (daily, 1,252 days in IRR; 16 data breaks excluded):
  - every risk-based method beat equal weight out of sample: minimum variance 38.3% a year
    (Sharpe 1.29) vs equal 32.0% (1.12);
  - TSE costs are heavy: minimum variance paid 6.7% and mean-variance 15.5% in cumulative
    costs;
  - daily VaR backtests pass (Kupiec p 0.38-0.59).
- **AAPL + SPY + GC=F (through the UI):**
  - 1,360 weeks from 2000; at equal weights AAPL carries 61% of the risk, and minimum
    variance drops it;
  - GFC: -18.3% (equal) vs -10.5% (minimum variance); COVID crash: -15.7% vs -11.9%;
  - VaR backtests reject (20-25 exceptions vs 11.5).
- **Mixed USD (AAPL, خودرو, BTC, XAU reference):** only 118 common weeks (BTC since 2024).
  The window adapts to 59; FHS VaR and the backtests are reported unavailable instead of
  computed on too little data.
- **Holdings, TSE book** (وبملت 100k shares, 100 short calls and 50 long puts on it, خودرو
  100k):
  - daily over 3,234 days: 99% one-day VaR 4.9M IRR (2.3% of value), ES 5.9M;
  - COVID episode +9.9M (TSE rallied then);
  - a -10% shock to وبملت costs 5.6M, against 14.7M on the stock alone.
- **Holdings, mixed USD book:** weekly, VaR $985 (10% of value); BTC is 82% of exposure.
- **Fixed after real data:**
  - alignment keyed by the venue: AAPL vs SAP.DE aligned daily across New York and
    Frankfurt; now per instrument session;
  - FHS VaR crashed on 14 out-of-sample weeks; the window now adapts, and VaR methods refuse
    short samples;
  - options were repriced from the underlying's daily close instead of their quote
    snapshot's spot, so a straddle behaved directionally;
  - the concentration denominator used gross leg exposure, so shares summed to 32% for a
    hedged book.

**Tests (executed 2026-10-26)**
- Backend: 492 passed, 5 skipped, on SQLite and on PostgreSQL (sequential runs); ruff clean.
  The first full run had one failure: Q-6's funding API test assumed the clock of the day
  it was written. Its fake feed now ends at the current settlement.
- Frontend: 47 passed; `tsc` clean; build OK.
- New in `tests/test_portfolio.py` (9 tests):
  - Ledoit-Wolf (PSD, more shrinkage with fewer observations);
  - minimum variance ~ 1/sigma^2 and the two-asset closed form;
  - exactly equal risk contributions; inverse volatility; caps and infeasible caps;
  - mean-variance refused without risk aversion and tilting to the higher mean;
  - the out-of-sample backtest charges costs and trades drift back;
  - parametric VaR/ES vs closed form; historical on a known sample; FHS reacting to
    volatility;
  - Kupiec passing on iid data and rejecting under planted volatility clustering;
  - worst windows and episodes;
  - aligned returns: EUR asset converted to USD, data break excluded, weekly across
    sessions, missing FX refused;
  - holdings: full repricing shows straddle convexity (+20% and -20% both gain); theta;
    volatility shock;
  - gate: warning only without limits, veto on concentration, VaR checked;
  - the API.
- Frontend (1 new test): the Portfolio page picks instruments, sends no risk aversion unless
  given, shows weights, out-of-sample backtests, episodes and holdings VaR.

**Limitations**
- **Return model:** historical and normal VaR are one period, and volatility is unchanged in
  repricing (no smile or volatility-of-volatility scenarios).
- **Coverage:** mixed portfolios are limited by the shortest history (BTC on KuCoin from
  2024), and weekly alignment cuts samples by five.
- **FX:** only EUR/USD and USD/IRR; the TGJU rate is a reference, not executable. USDT = USD
  is assumed.
- **Costs and margin:** per-side preset costs (no market impact); short options and margin
  are not modelled.
- **Not checked:** liquidity at the portfolio level and correlation breakdowns beyond the
  dated episodes.
- **Data quality:** the TSE data-break rule is the shared one (see "Q-6 follow-up"): breaks
  beyond 20% are excluded, and adjustments are fetched from TSETMC with same-day actions merged.

**Q-8 acceptance criteria (as set after Q-7):**
- **Time-series statistics:** ADF and KPSS stationarity, structural breaks (CUSUM /
  Bai-Perron style with statsmodels); ARIMA baselines with out-of-sample comparison against
  a random walk.
- **Relative value:** Engle-Granger and Johansen cointegration on pairs and baskets, with
  half-life, all with multiple-testing caveats.
- **Experiment tracking:** each analysis run (backtest, volatility comparison, portfolio
  construction) stored with inputs, data range, code version and results, listable and
  reproducible.
- **Quant analyst integration:** compact evidence lines for portfolio and statistics results,
  within the evidence budget, checked by the existing claim validation.
- Hardening: an end-to-end run on real data across modules; README and PROJECT_STATUS
  final; the feature matrix (implemented and tested / partial / data-blocked / not
  applicable) for the whole quant upgrade.

### Q-8: Statistics, experiments, integration (2026-10-26)

**Built**
- `quant/timeseries.py`:
  - **Stationarity:** ADF (lags by AIC) and KPSS on log price and log returns, read jointly
    (stationary / unit root / inconclusive / conflicting); KPSS p-values at the table bound are
    reported as bounds.
  - **Breaks:** CUSUM of the return mean; variance regimes by binary segmentation with the LWZ
    penalty. BIC over-split a planted single break; LWZ finds it within 8 days on four seeds,
    with no false break on constant variance.
  - **ARIMA baseline:** orders (0,0)-(1,1), AR(2), MA(2) by AIC; one-step out-of-sample
    forecasts with parameters refit on past data only. Compared with a random walk:
    out-of-sample R2, DM on squared errors, direction hit rate (flagged uninformative for a
    constant forecast). Gross of costs.
  - `clean_close` rebuilds closes without data breaks on price-limited markets.
- `quant/cointegration.py`:
  - Engle-Granger per pair (both orderings), Johansen rank for baskets of up to 12;
  - half-life, current z-score, and a hold-out ADF of the spread at the hedge ratio from the
    first 70%;
  - Bonferroni and Benjamini-Hochberg adjustment; `credible` = BH p < 0.05 and the hold-out
    holds.
- **Experiments:**
  - an `experiments` table (migration 0016) and `app/experiments.py` with runners for
    `timeseries`, `volforecast`, `portfolio` and `cointegration`, all supporting an `end`
    cut-off;
  - a re-run uses the stored parameters on the stored data range and compares the summary
    numbers (reproduced, data range same, code changed);
  - backtests (own table since M6) are listed with them;
  - portfolio construction and the volatility panel now store a run each time; the old GET
    volatility endpoint still works, uncached runs are not stored.
- **Quant evidence:** a time-series diagnostics line (cached per instrument and last bar) and a
  paper-book line (holdings VaR/ES and concentration of open paper positions in the
  instrument's currency).
- **Fixes found on the way:** the same symbol on two venues collided in portfolio labels (now
  "symbol (venue)").
- **UI:** a `StatisticsPanel` on instrument pages; a cointegration table on the Portfolio page;
  an Experiments page with re-run.

**Real data (dev DB, 2026-10-26)**
- **ARIMA vs random walk** (last 500 returns):
  - SPY, AAPL and EUR/USD: AIC picks a constant mean; R2 0.1% / 0.1% / -0.2%, no
    predictability;
  - BTC: -1.4%;
  - TSE stocks: ARMA(1,1) with out-of-sample R2 2.1% (خودرو), 2.5% (فولاد), 3.4% (وبملت);
    only وبملت beats the random walk significantly (DM p 0.003, direction 285/495). Consistent
    with serial correlation from TSE price limits; gross of the ~0.9% round trip.
- **Stationarity:** every log price is a unit root and every return series stationary, except
  BTC's price (only 1,008 days: "conflicting").
- **Variance regimes:** 3-6 on long histories; خودرو shows a 2009 regime with 0.19% daily
  volatility (market freeze).
- **Cointegration:**
  - SPY, AAPL, TGJU gold, GC=F (weekly, 1,104 weeks): gold reference vs gold futures p 1e-13,
    yet not credible. The 2000-2018 hedge ratio (1.099 vs 1.036 on the full sample) leaves a
    trending spread in the hold-out (ADF p 0.98): static-ratio cointegration is fragile even
    for the same asset.
  - TSE four stocks: no pair below p 0.15, Johansen rank 0.
- **End-to-end:** 13 calls across Q-1 to Q-8 on real data all returned 200. A stored
  time-series run re-ran reproduced exactly. Slowest: the Q-3 volatility report for خودرو
  (15.6 s) and US/EU portfolio construction (12.2 s).

**Tests (executed 2026-10-26)**
- Backend: 499 passed, 5 skipped, on SQLite and on PostgreSQL (sequential runs); ruff clean.
  9 warnings: 3 traced to statsmodels rank-deficiency notices (ADF on synthetic series in
  the Q-6 to Q-8 tests); the other 6 were not traced.
- Frontend: 49 passed; `tsc` clean; build OK.
- New in `tests/test_timeseries_experiments.py` (7 tests):
  - ADF/KPSS on a random walk;
  - a planted variance break recovered on three seeds and none on constant variance; CUSUM;
  - ARIMA finds a planted AR(1) and nothing in a random walk;
  - data breaks cleaned only under price limits;
  - a planted cointegrated pair credible among six tests, with exact Bonferroni/BH
    adjustments;
  - experiments stored and reproduced; newer data outside the range keeps them reproduced;
  - a changed stored bar and changed code are reported;
  - the API (cointegration, volforecast, construct stored, list, get, re-run, 422/404);
  - both new evidence lines.
- Frontend (3 new tests): the statistics panel, the Experiments page with re-run, the
  volatility panel storing its run.

**Limitations**
- **ARIMA:** linear and gross of costs; direction tests ignore magnitude. A significant TSE
  result is not a tradeable edge after ~0.9% round trips.
- **Breaks:** binary segmentation is an approximation of Bai-Perron (not the global
  optimum); only mean (CUSUM) and variance breaks are searched.
- **Cointegration:** static hedge ratios only (no Kalman or rolling); multiple-testing control
  covers the pairs of one run, not runs repeated over time.
- **Experiments:** reproduce exactly only while stored bars and adjustments are unchanged;
  differences are reported, not prevented.

## Final feature matrix: quantitative engine upgrade (Q-1 to Q-8)

Status: IMPLEMENTED_AND_TESTED (code and automated tests, run on real data) /
PARTIALLY_IMPLEMENTED / BLOCKED_BY_DATA / NOT_APPLICABLE.

| Capability | Status | Where / notes |
|---|---|---|
| Contract terms (underlying, multiplier, strike, expiry, right, exercise, settlement) | IMPLEMENTED_AND_TESTED | Q-1; TSE terms from TSETMC fields. Exercise style from a secondary source (unverified), settlement unknown: both disclosed. |
| TSE/IFB option chains and quote checks | IMPLEMENTED_AND_TESTED | Q-1; snapshots forward-only, no per-quote timestamps |
| US equity options | BLOCKED_BY_DATA | no official free source (Yahoo options unofficial) |
| Crypto options (Deribit) | BLOCKED_BY_DATA | HTTP 403 here; needs `FORSYN_MARKETDATA_PROXY` |
| Rate curves (IRR T-bills, USD CMT proxy, user override) | IMPLEMENTED_AND_TESTED | Q-1, Q-3 history |
| BSM, 16 Greeks, IV, bounds, parity | IMPLEMENTED_AND_TESTED | Q-2 |
| Contract-aware model selection | IMPLEMENTED_AND_TESTED | Q-2, Q-4 (BSM / Black-76 / CRR, unavailable when unknown) |
| Black-76 | IMPLEMENTED_AND_TESTED | Q-4; calculator and selection. No futures options in reachable data. |
| CRR/trinomial lattices, American exercise, cash dividends, American IV | IMPLEMENTED_AND_TESTED | Q-4 |
| Monte Carlo (antithetic, control variates, Asian, barrier) | IMPLEMENTED_AND_TESTED | Q-4; research payoffs |
| Realized volatility, IV history, rank/percentile | IMPLEMENTED_AND_TESTED | Q-3; IV history close-based (varying tenor) |
| Smiles, term structure, SVI with arbitrage checks | IMPLEMENTED_AND_TESTED | Q-3; most TSE expiries too thin to fit |
| Heston, SABR, local volatility | BLOCKED_BY_DATA | chains too thin to calibrate |
| Strategy engine, templates, Greeks, scenarios, TSE constraints | IMPLEMENTED_AND_TESTED | Q-5; executable prices, daily bands |
| Delta-hedged / volatility-premium research | BLOCKED_BY_DATA | needs a quote history (snapshots start Q-1) |
| GARCH / GJR / EGARCH / HAR / EWMA with OOS QLIKE and DM | IMPLEMENTED_AND_TESTED | Q-6 |
| Perpetual funding, mark/index, basis, OI | IMPLEMENTED_AND_TESTED | Q-6; KuCoin only, OI history forward-only |
| Funding history in backtests | IMPLEMENTED_AND_TESTED | Q-6 |
| Funding on Bitget/Gate | PARTIALLY_IMPLEMENTED | venues reachable for bars; funding not wired |
| Dated futures, forward curves | BLOCKED_BY_DATA | Yahoo continuous futures only |
| Swaps | NOT_APPLICABLE | no data or contracts |
| Portfolio inputs (multi-currency, calendars, data breaks) | IMPLEMENTED_AND_TESTED | Q-7; FX: EUR/USD, USD/IRR (reference), USDT = USD |
| Construction (equal, inverse vol, min variance, risk parity, mean-variance; LW covariance) with OOS comparison and costs | IMPLEMENTED_AND_TESTED | Q-7 |
| VaR/ES (historical, parametric, FHS), Kupiec/Christoffersen | IMPLEMENTED_AND_TESTED | Q-7 |
| Stress tests (worst windows, dated episodes, user shocks) | IMPLEMENTED_AND_TESTED | Q-7 |
| Holdings risk with full option repricing | IMPLEMENTED_AND_TESTED | Q-7; volatility held constant |
| Portfolio limits in the risk gate | IMPLEMENTED_AND_TESTED | Q-7; user-set only, never assumed |
| Stationarity, breaks, ARIMA baselines | IMPLEMENTED_AND_TESTED | Q-8 |
| Cointegration (EG, Johansen) with multiple-testing control | IMPLEMENTED_AND_TESTED | Q-8 |
| Experiment tracking and reproduction | IMPLEMENTED_AND_TESTED | Q-8 (backtests since M6) |
| Factors, cross-sectional ranking | BLOCKED_BY_DATA | bars are fetched per instrument; no full-universe history |
| ML forecasting | PARTIALLY_IMPLEMENTED | Kronos forecast analyst (pre-Q); no further ML in this upgrade |
| Quant analyst integration | IMPLEMENTED_AND_TESTED | options, volatility models, funding, time series, paper book; within the evidence budget |

## Next step

All 12 milestones, the technical analyst upgrade and the quantitative engine upgrade (Q-1 to
Q-8) are complete. Possible follow-ups:
- set the risk limits on the Risk page (including the optional portfolio VaR/ES and
  concentration limits) so plans can be approved;
- option data beyond TSE: Deribit through `FORSYN_MARKETDATA_PROXY`; US options need a
  source you approve;
- funding on Bitget/Gate; more FX pairs for multi-currency portfolios;
- confirm the TSE option exercise style and settlement against the exchange specification;
- add a second LLM provider key (e.g. Mistral) for model diversity on the board;
- connect a fundamentals or news source;

Live order execution stays out of scope unless separately approved.
