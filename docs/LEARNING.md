# Learning log

One entry per lesson: the concepts covered, how well they landed, and what to revisit. Later sessions read this to pick up where the last one stopped.

## Covered by hand (R01–R06)

Crate setup, `.env` config loading, `thiserror` error types and `anyhow` in `main`, an axum route (`GET /api/health`), testing the router with `oneshot`, `tracing` logs and request tracing.

## Lessons

- **R07: serving the frontend (mostly hand-written):** router composition (`nest` + `fallback_service`), closing the `/api` namespace with its own fallback, required vs. optional config keys, test isolation with per-test `TempDir`. Solid: the human wrote the no-leak test unprompted.
