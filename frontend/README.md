# MedNexus service status

Use Node 24 with npm. From `frontend/`, run `npm ci`, then `npm test` and
`npm run build`. The build runs strict TypeScript checks and writes `dist/`.
The tests use Vitest, jsdom and Solid Testing Library's Solid 2 release candidate;
they need no running services.

## Run locally

1. Follow [backend setup](../backend/README.md) for MySQL and `backend/.env`.
   Keep `STATIC_DIR=../frontend/dist`. From `backend/` run
   `SQLX_OFFLINE=true cargo run --locked` (Bash). This uses cached query metadata
   at compile time so Rust can migrate a fresh database at startup. MySQL must
   still be running.
2. Open the Rust root, normally `http://127.0.0.1:3000/`. It serves the build
   directly; Vite is not needed. Compare the three rows with `/api/health`.
   With MySQL connected but Python stopped, expect Rust and MySQL reachable
   and Python unavailable. Click **Refresh** to repeat the GET.
3. For hot reload, run `npm run dev` from `frontend/` and open the printed URL.
   Vite forwards `/api` to `http://127.0.0.1:3000`. For a different Rust port,
   use e.g. `API_ORIGIN=http://127.0.0.1:3152 npm run dev` in Bash.
   Stop Rust and refresh the check in the open page: the API check should fail
   and both dependencies should be unknown. Restart Rust and retry.

## Combined Python check

Once the AI service is available, start it on the loopback address configured
as Rust's `PYTHON_URL` (normally `http://127.0.0.1:8000`). Check that its
`GET /health` returns `status: "ok"` and booleans for `qdrant` and `ollama`.
Verify Rust's `GET /api/health` returns `ai: true` and refresh the page. Python
should now be reachable even if Qdrant or Ollama reports false. Stop Python
and refresh again to confirm only that row changes. The browser calls Rust
only. Allow up to 65 seconds per check for Rust's 60-second Python timeout.
