# CLAUDE.md

**Read `AGENTS.md` first.** It contains the engineering rules for this repository. This file only adds Claude Code workflow notes and never overrides `AGENTS.md`.

## Workflow
1. Inspect before changing: read the relevant module, its tests and the matching doc (`docs/architecture/*`, `docs/api/*`).
2. For Next.js work, read `apps/web/AGENTS.md` and the bundled docs in `apps/web/node_modules/next/dist/docs/`.
3. Make the change together with its tests. Keep the scope inside the current phase.
4. Verify with real commands and report the actual results:
   * `services/api`: `uv run ruff format --check . && uv run ruff check . && uv run mypy && uv run pytest`
   * `apps/web`: `pnpm typecheck && pnpm lint && pnpm test && pnpm build`
5. Update docs and ADRs when behaviour or decisions change.

## Commands (Windows PowerShell or bash)
* Backend: `cd services/api; uv sync; uv run python -m app`
* Frontend: `cd apps/web; pnpm install; pnpm dev`
* Local Postgres: `docker compose up -d db` (needs `LOCAL_POSTGRES_PASSWORD` in the root `.env`)
* Migrations: `cd services/api; uv run alembic upgrade head` (uses `DIRECT_DATABASE_URL`)
* Live Binance check (manual, network): `uv run pytest -m live` or `uv run python -m scripts.binance_feasibility`

## Ask the user before
Starting the next phase, adding dependencies beyond the phase's needs, provisioning Neon or any cloud resource, creating exchange API keys, committing, pushing, or deploying.
