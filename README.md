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

## Tests

```powershell
cd backend;  .venv\Scripts\python -m pytest     # SQLite by default; set TEST_DATABASE_URL for Postgres
cd frontend; npm test; npm run build
```

## Environment variables

All live in the repo-root `.env` (git-ignored); see `.env.example` for the full list and defaults.
Secrets stay in the backend: the browser talks only to the backend through the `/api` proxy.

| Variable | Purpose |
|---|---|
| `POSTGRES_USER/PASSWORD/DB/PORT` | docker-compose database |
| `DATABASE_URL` | SQLAlchemy URL used by the API and Alembic |
| `FORSYN_ENV`, `FORSYN_LOG_LEVEL`, `FORSYN_LOG_JSON` | runtime mode and logging |
| `FORSYN_API_HOST`, `FORSYN_API_PORT`, `FORSYN_CORS_ORIGINS` | API binding (keep loopback) |
| `FORSYN_CRYPTO_VENUES` | enabled crypto venues (JSON list) |
| `FORSYN_MARKETDATA_PROXY` | optional http/socks5 proxy for exchange requests |
| `TEST_DATABASE_URL` | optional Postgres for tests |
| `FORSYN_LIVE_TESTS` | `1` runs tests that hit real exchange APIs |

## Market data (crypto)

Open **Data sources** in the UI: check a venue's reachability from your network, then sync
its instrument list. On an instrument page, **Fetch latest** downloads closed 1h/4h/1d bars
(about 1000 bars the first time, then only new bars). Data comes from public, keyless exchange
endpoints via [CCXT](https://github.com/ccxt/ccxt). Each exchange's terms of use apply.

## Data integrity rules

No fabricated market data. All data is labeled with its source and retrieval time, and
delayed, cached, simulated and missing data are labeled as such. Synthetic data appears only in
labeled tests.
