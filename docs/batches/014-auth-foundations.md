# Batch 014 — S4 auth foundations (plan 014)

Base `f0334b0727d662eba04d1672439c46f15da8373e`. All planned issues included:
#80 `5b2707d`, #81 `e9be000`, #82 `895f2ea`. Combined code `a306b45`.

## Reading order and demo

1. `backend/migrations/0003_identity.sql` preserves S3 documents and jobs with
   nullable actor references. `backend/src/identity.rs` normalizes email, rejects
   unexpected fields, creates only regular users through registration and checks
   exact passwords with salted Argon2id off the async runtime. The first-admin
   seed locks a single completion row so a restart cannot undo demotion or reset
   credentials. See `backend/src/main.rs` for startup order and `backend/README.md`
   for the optional seed pair and JSON payload. Remove both settings after setup.
   With the documented grants and DATABASE_URL targeting a disposable MySQL 8.4
   control schema, run `SQLX_OFFLINE=true cargo test --locked --test identity`
   in `backend/` for migration, credentials and process restart demonstrations.
2. `ai-service/app/main.py` already deletes by UUID through `app/qdrant.py`.
   No production change needed. In the documented Python 3.14 venv with
   `QDRANT_TEST_URL` pointing to a disposable instance, run
   `python -m pytest -q tests/test_index.py -k delete`. Check two target chunks
   disappear from hybrid search, an unrelated point survives unchanged, repeat
   and missing deletes return 204, invalid IDs return 422 and outages return 503.
3. `frontend/src/AccountForms.tsx` exposes login and registration callbacks with
   email and password only. Registration counts Unicode code points as Rust does.
   In `frontend/`, run `npm ci` then `npm test -- AccountForms` for validation,
   pending, generic failure and retry. The worker also checked Tab/Enter, focus,
   retry and URL/storage behavior in headless Edge with test callbacks.

## Integration evidence and limits

- Rust with `SQLX_OFFLINE=true`: `cargo fmt --check`, `cargo clippy --locked
  --all-targets -- -D warnings`, `cargo test --locked` passed (108 tests;
  separate loopback MySQL instance and disposable SQLx databases).
- Fresh venv from `ai-service/requirements.txt`: `python -m pip check` clean;
  `python -m pytest -q` passed 224 including live disposable Qdrant collections.
- `npm test` passed 93; `npm run build` passed TypeScript and Vite.
- Full review of `67a5fc9` blocked on Unicode email parity and ambiguous `.env`
  quoting. #80 `614bc3d` documents literal single quotes and tests real startup
  with a Unicode admin and a password containing spaces and a dollar reference.
  #82 `dffedaa` aligns both forms with Rust instead of native email validation.
  On `36874b5`, Rust fmt, locked Clippy and all 7 `--test identity` tests passed;
  frontend tests passed 99 and the production build passed. The new Unicode case
  ran in jsdom, not a live session. Other Rust and Python results are unchanged.
- Dispatch including focused recheck: three initial workers, one correction each
  for #80 and #82, one full review and one fix-only recheck (7 of 8 calls).

This is not access control yet. No login page is mounted or session issued.
#83/#84 connect routes, guards, request attribution and navigation next. #85/#86
own admin actions and cross-store deletion; #87 verifies the complete flow.
