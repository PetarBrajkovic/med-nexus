# 001 — Live status and import recovery

Base `79912961b8e7298d2135a03f3225178502ea46ea`. Included #52 `b316824`,
#40 `e1c4341`, #37 `4957d99`. No selected work excluded. #39 waits for
#37's router and repository changes; #43 and #45 can build on the schemas.

## Reading order

1. `frontend/src/App.tsx` reads `/api/health` on load and refresh. A failed
   Rust check leaves downstream status unknown, not falsely unavailable.
2. `backend/src/routes.rs` checks MySQL and Python concurrently. Follow
   `ai-service/app/main.py` into the bounded probes. Python reachability does
   not imply retrieval readiness. `app/schemas.py` defines future S1 messages,
   not stub endpoints.
3. `backend/src/main.rs` interrupts running jobs at startup. `backend/src/imports.rs`
   and `backend/src/db/{jobs,documents}.rs` handle atomic reopening, batched
   PMID lookup, skips and UUID reuse. A process-local writer lock trades
   throughput for safe overlapping imports; use one Rust instance per DB.
   Retry refetches abstracts for persisted failed/pending documents. Re-import
   PMIDs not saved before interruption.

Review correction for #37 (`96e9726`): mixed batches persist skipped counts
before fetching other documents. Retrying an interrupted zero-total job returns
409 `import_unresolved` rather than reporting false success. A completed empty
job remains retryable. Regression tests cover both findings; the checks below
were repeated after the fix, including the browser outage and restoration.

## Reproduce on Windows

Follow the three service READMEs. Use a dedicated MySQL database and the
SQLx test grants. In `frontend/` run `npm ci`, `npm test`, `npm run build`.
In `ai-service/` create the documented Python 3.14 venv, install requirements
and run `.venv/Scripts/python -m app`. In `backend/` set up `.env` with the
matching Python URL and run `cargo run --locked` (use `SQLX_OFFLINE=true`
for a fresh database). Open the Rust root (default http://127.0.0.1:3000/).
Stop only the test Python process, refresh, restart it and refresh again.

## Verification

- Integration: migrations, `cargo fmt --check`, `cargo clippy --all-targets -- -D warnings`,
  `cargo test` (51 passed) and offline locked build passed. See `backend/tests/imports.rs`
  for recovery and retry cases using real MySQL and test-only Python responses.
- Fresh Python 3.14 install, seven imports, `pip check` and pytest (27 passed).
  Frontend clean install, Vitest (6 passed), strict type check and build passed.
- Headless Edge loaded the built UI from Rust on 3101. MySQL stayed reachable;
  Python on 8101 changed reachable → unavailable → reachable in both UI and API.
  Qdrant and Ollama reported false. Live indexing and retrieval are not yet implemented.
