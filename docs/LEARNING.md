# Learning log

One entry per lesson: the concepts covered, how well they landed, and what to revisit. Later sessions read this to pick up where the last one stopped.

## Covered by hand (R01–R06)

Crate setup, `.env` config loading, `thiserror` error types and `anyhow` in `main`, an axum route (`GET /api/health`), testing the router with `oneshot`, `tracing` logs and request tracing.

## Lessons

- **R07: serving the frontend (mostly hand-written):** router composition (`nest` + `fallback_service`), closing the `/api` namespace with its own fallback, required vs. optional config keys, test isolation with per-test `TempDir`. Solid: the human wrote the no-leak test unprompted.
- **R-cleanup: module boundaries (agent-written):** `mod` declares the module tree from the crate root, `use` only shortens paths (fixed the "`use` = import" misconception); privacy looks downward (children see private items); a package holds several crates, `tests/*.rs` are separate crates that only see `lib.rs`; thin `main` gathers the outside world (env, logger, port, later the DB pool) and hands plain values to `lib`; fields are private by default, `pub` fields for plain data, getters when an invariant must hold; unit vs integration tests. Landed: `mod`/`use`, privacy, the thin-main rule (applied correctly to the R08 pool after one correction). Revisit: what makes an item `pub`. He reached for "tests use it"; the answer is "someone outside the module uses it".
