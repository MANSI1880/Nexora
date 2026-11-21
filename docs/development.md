# Development & Collaboration Guide

## Local Setup

### 1. Clone & Environment
Clone the repository and copy `.env.example` to `.env`. Fill in local values.

### 2. Frontend Setup (Shreya)
Navigate to `frontend/`. Use `npm install` and `npm run dev`.

### 3. Backend & AI Setup (Yukti & Mansi)
Navigate to `backend/`. Use `pip install -r requirements.txt`. Run using `uvicorn app.main:app --reload`.
*(Since AI and Backend share the Python environment, keep `requirements.txt` updated for both FastAPI and LangGraph dependencies).*

**Set a JWT secret before the first start.** `JWT_SECRET` is required in every environment, local development included; there is no built-in fallback. Generate one and put it in the root `.env`:

```bash
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

The backend refuses to start if it is missing, shorter than 32 characters, repetitive, or a known default/placeholder (including the one in `.env.example`). Keep the same value across restarts and workers so issued tokens stay valid. Real environment variables take precedence over `.env` files, so a stale `DATABASE_URL` exported in your shell wins over `.env`.

### 4. Docker Compose
Run `docker-compose up` to spin up the Database, Backend, and Frontend locally. A one-shot `migrate` service applies `alembic upgrade head` before the backend starts. It needs `JWT_SECRET` in the root `.env` (Compose stops with an error otherwise). This stack is for local development only (fixed database credentials), so its ports are bound to `127.0.0.1`; never deploy it as-is.

After building images (and always before pushing one anywhere), verify they contain no environment files, database credentials or JWT secrets; this exits non-zero on any finding and never prints secret values:

```bash
python docker/check_image_secrets.py naxora-backend naxora-migrate naxora-frontend
```

`.dockerignore` rules must use `**/` (e.g. `**/.env`): a bare `.env` only matches the build-context root, which is how `backend/.env` once ended up inside the backend image.

### 5. Running Tests Safely
Tests never touch the database in `.env` or call Gemini by default. `backend/tests/isolation_guard.py` (loaded by `backend/tests/conftest.py` and the repo-root `conftest.py`, so it applies however pytest is started) pins `DATABASE_URL` to a local test database, blanks `GEMINI_API_KEY`, blocks outbound DNS, and refuses to run when `ENVIRONMENT=production`. Tests are excluded from Docker images.

The app enforces the critical parts itself, so they hold even with `pytest --noconftest`: whenever pytest is loaded (or `NEXORA_TEST_MODE=1`), `app/database/config.py` ignores `DATABASE_URL` and uses only `TEST_DATABASE_URL`, refusing anything but a loopback database whose name contains "test" (or SQLite) before an engine is created, and `app/agents/gemini.py` withholds the Gemini key unless `RUN_LIVE_LLM_TESTS=1`. The DNS guard and the `db`/`live_llm` skip hooks still need the conftest files.

```bash
docker compose -f docker-compose.test.yml up -d   # disposable Postgres on 127.0.0.1:5433
.venv/Scripts/python -m pytest                   # from the repo root
```

Tests marked `db` are skipped with a clear reason when the test database is not running. Tests marked `live_llm` (real Gemini calls) only run with `RUN_LIVE_LLM_TESTS=1`. Tests marked `docker` need a Docker daemon (set `DOCKER` to the CLI path if it is not on `PATH`). Frontend: `npm test`, `npm run lint`, `npx tsc --noEmit` in `frontend/` (`npm test` needs Node 22.18+, which runs TypeScript tests natively).

Rate limiting in tests: the guard sets `RATE_LIMIT_BACKEND=memory` and resets the counters before every test, so tests never throttle each other. That in-memory store is refused outside a test process; the real Postgres limiter is covered by `backend/tests/test_rate_limits.py`, including persistence across separate engines and a separate process.

After pulling these changes, apply the new migration (adds `rate_limit_counters`): `docker compose up` runs it via the `migrate` service; outside Compose run `alembic upgrade head` from `backend/`.

## Database Migrations
Schema changes ship as Alembic migrations in `backend/alembic/versions/`. The API never migrates on startup, so running several replicas is safe.

- **Local / Compose:** the `migrate` service runs once per `docker-compose up`.
- **Deployments:** run `alembic upgrade head` (from `backend/`, with the target `DATABASE_URL`) as a single release step *before* rolling out new API replicas, e.g. a one-off job or a pre-deploy command. Do not add it to the API container's start command.
- Migration runs take a Postgres advisory lock (`app/database/migration_lock.py`), so two overlapping jobs are serialized rather than racing.
- Preview SQL without connecting: `alembic upgrade head --sql`.
- Never run migrations against the shared/production database without the team's sign-off.

## Integration Strategy & Contracts
To allow Mansi, Yukti, and Shreya to work independently:
1. **Shared Schemas First**: Yukti and Mansi must agree on the Pydantic schemas in `backend/app/schemas/` before writing logic. The `ChatResponse` model is the central contract.
2. **Mocking**: 
   - Yukti provides mock endpoints for the Frontend.
   - Mansi builds LangGraph agents that can be run independently via CLI scripts before wiring into FastAPI routes.
3. **Git Workflow**: Use feature branches (`feature/frontend-login`, `feature/backend-auth`, `feature/ai-router`). Merge into `main` via PRs. Do NOT modify another team member's domain without communication.
