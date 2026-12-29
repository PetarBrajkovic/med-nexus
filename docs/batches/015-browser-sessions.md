# Batch 015 — S4 browser sessions (plan 015)

Base `7e91c66f59cb3963a685f50c8b7d3a7914fb6852`. #83 `f172dd8` and #84
`6f878db`, combined at `4b9a053`. No planned exclusions. Two initial workers,
one full review, one #83 correction and one focused recheck (5 of 6 calls).

## Trace and demo

1. Follow `backend/README.md` (Browser sessions) for MySQL, the one-time
   admin seed and trusted origins. Build the SPA with `npm ci` and `npm run build`
   in `frontend/`. From `backend/`, run `SQLX_OFFLINE=true cargo run --locked`.
   Rust applies `0004_sessions.sql` on startup. Use the configured Rust URL.
2. Create an account at `/register`, log in and refresh `/search`. In
   `frontend/src/App.tsx` and `session.ts`, `/api/me` restores navigation.
   A protected 401 returns to login; 403 keeps the account signed in. Try
   `/import` as a reader, then log out and sign in as the seeded admin.
3. Read `backend/src/routes.rs`, `auth.rs`, then `db/sessions.rs`. Rust checks
   Origin, rotates an opaque HttpOnly cookie on login and stores only user ID
   in session data. Role lookup per protected request makes demotion immediate
   even if navigation reflects the old role until refresh. PubMed jobs require
   admin; PDF jobs remain shared. Retry preserves original attribution.

## Verification and limits

- Isolated MySQL 8.4, `SQLX_OFFLINE=true`: `cargo fmt --check`, `cargo clippy
  --locked --all-targets -- -D warnings`, `cargo test --locked` (113 passed)
  and `cargo build --locked` passed. Includes expiry, demotion, multipart Origin
  and actor checks.
- `npm test` (103 passed) and `npm run build` (TypeScript and Vite) passed.
  With README smoke dependencies, pip check and 15 unit checks across
  `scripts/s{1,2,3}-smoke/test*.py` passed. `git diff --check` clean.
- Headless Edge against the Rust-served build and disposable MySQL: reader
  registration, login, reload, hidden import, server-side import 403, admin
  import navigation, foreign-Origin logout 403, valid logout and subsequent
  `/api/me` 401 passed. No live AI ingestion or Vite dev proxy in this check.
  The historical smoke clients now sign in; full S1–S3 scenarios were not rerun.
- Next: admin actions and deletion (#85/#86), then live S4 verification (#87).
  Audit logging belongs to S5.

## Review correction

Full review of `d20c1a3` found that tower-sessions skipped renewal on 5xx.
#83 `595334d` renews a validated, still-live session on server errors without
changing the response body or status. If MySQL cannot renew it, the original
error remains and no renewal cookie is sent. The existing search outage test
now checks both the 502 and eight-hour renewal. Integrated fmt, locked Clippy
and all 28 `cargo test --locked --test http` checks passed after correction.
Other results above are from `4b9a053`; the browser flow was not repeated.
