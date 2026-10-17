# Project status

_Last updated: 2026-10-17 · Current milestone: **3 — Iranian markets (in progress)**_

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
| 3 | Iranian markets: TSETMC, Codal | in progress |
| 4 | Other adapters: intl equities, gold, forex | — |
| 5 | Technical analysis | — |
| 6 | Quant engine and backtesting | — |
| 7 | LLM infrastructure | — |
| 8 | Specialist agents | — |
| 9 | Investment board | — |
| 10 | Trade planning and risk gate | — |
| 11 | Paper trading and monitoring | — |
| 12 | Hardening | — |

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

## Next step

Milestone 3: Iranian markets. Verify TSETMC and Codal reachability from this machine (with and
without VPN), then build adapters for instruments (stable `insCode`, Persian names), daily
adjusted and unadjusted prices, the Tehran trading calendar, rial/toman handling, Persian
search normalization (ي/ی, ك/ک) and Codal disclosures.
