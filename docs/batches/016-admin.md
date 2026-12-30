# Batch 016 — S4 administration (plan 016)

Base `146e153f25ceae0b5f9fc0dd0f524ed07ee7576f`. #85 `70b50c1` and #86
`ada8dec`, combined at `3e20a7c`. No planned exclusions. Two initial workers
and one independent review (3 of 6 calls).

## Demo and reading order

1. Use disposable data. Follow `ai-service/README.md` for Qdrant and Python,
   `backend/README.md` for MySQL and admin seed. In `frontend/` run `npm ci`
   and `npm run build`. From `backend/` run `SQLX_OFFLINE=true cargo run --locked`;
   startup applies `0005_document_deletion.sql`.
2. Register a reader in a separate browser profile. As admin visit `/admin`.
   Confirm the reader email to promote. The existing reader session has access
   on its next API request; reload for updated navigation. See `frontend/src/App.tsx`,
   `AdminPage.tsx` and `admin.ts`: a cancelled confirmation sends no mutation;
   a failed refresh after a successful change retries the read, not the write.
3. Upload a disposable PDF and let ingest finish. Reload documents, check title
   and UUID and delete. See `backend/src/admin.rs`, `db/documents.rs` and
   `python/mod.rs`. Rust checks the admin role, refuses active jobs, marks the
   row so ingest retries skip it, then removes Qdrant points, the PDF and finally
   the MySQL row (section summaries cascade). A failure leaves a visible retry
   target. Restore the failed dependency and retry. An absent row returns 204.

## Verification and limitations

- Combined Rust build with disposable MySQL 8.4 and `SQLX_OFFLINE=true`:
  `cargo fmt --check`, `cargo clippy --locked --all-targets -- -D warnings`,
  `cargo test --locked` (116 passed) and `cargo build --locked` passed.
  Frontend `npm test` (111 passed) and build (typecheck + Vite) passed on
  the same frontend tree. `git diff --check` clean.
- The existing Python environment lacked pypdf. Installed the documented
  requirements in the integration worktree; `pip check` passed. Headless Edge
  against the Rust-served SPA, real Python, MySQL and Qdrant: reader API 403,
  UI promotion and same-session access, UI deletion and repeat DELETE passed.
  Confirmed the seeded PDF fixture, document, section and vector were removed.
  The #85 worker also verified busy-job rejection, Qdrant outage, file failure,
  successful retry and survival of unrelated evidence with live services.
- Seeded data, not model inference or full upload verification (#87). PubMed
  writer contention can reject an unrelated deletion until retry. Job state
  cannot cancel remote indexing that outlives a Rust timeout. No MySQL commit
  failure injection. Audit logging belongs to S5.
