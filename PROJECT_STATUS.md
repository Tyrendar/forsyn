# Project status

_Last updated: 2026-10-17 · Current milestone: **1 — Foundation (complete, Postgres run pending Docker)**_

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
| 1 | Foundation | ✅ done (see below) |
| 2 | Market data: crypto via CCXT, bars, freshness, charts | next |
| 3 | Iranian markets: TSETMC, Codal | — |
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
  Run on **SQLite only**; not yet run against Postgres.
- Frontend: `vitest` → 7 passed; `tsc -b` clean; `vite build` succeeds.
- Manual run (no DB): API starts; `/api/health` → 503 degraded; other endpoints → 503
  "Database unavailable"; UI shows the degraded status and the error message; logs are JSON with
  no secrets.

**Decisions**
- Instrument identity = `(venue, external_id)` (provider's stable ID), never the ticker alone.
- Enums are stored as VARCHAR + CHECK (`native_enum=False`) so they're cheap to extend and portable.
- Synchronous SQLAlchemy + psycopg 3; async only if profiling justifies it.
- Tests run the real Alembic migrations on throwaway SQLite; `TEST_DATABASE_URL` enables Postgres.
- Small shadcn-style components are hand-written (`components.json` is present for the shadcn CLI later).
- Toolchain versions installed: FastAPI 0.143, SQLAlchemy 2.1, Alembic 1.20, React 19.3,
  React Router 8, Vite 8, Vitest 5, TypeScript 7, Tailwind 4.

**Limitations / open items**
- Docker Desktop is not installed yet, so the app has **not been run against PostgreSQL**. Once it
  is installed: `docker compose up -d`, then `alembic upgrade head`, then rerun pytest with
  `TEST_DATABASE_URL`.
- Persian search does not yet normalize Arabic/Persian letter variants (ي/ی, ك/ک) or digits. Planned for M3.
- No instruments are seeded. They will come from adapters in M2 and later.

## Next step

Milestone 2: verify 2–3 CCXT exchanges (public endpoints) through the user's VPN, choose the first
reachable one, add a common market-data interface, OHLCV storage with source and retrieval-time
metadata, freshness/gap checks, instrument sync and a chart page.
