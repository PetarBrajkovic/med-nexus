# Batch 019 — recording history and reading the audit log

Planned row 019, base `e532d5c`, #91 `6096ee7`, #92 `3d1b5c3`, combined
`717e227`. Nothing excluded. Two initial workers and one independent review
at submission (3/6 calls); no corrections or recheck.

## Follow one question

`backend/src/answer.rs` validates and enriches the result before saving it.
`history.rs` stores the owner's complete response, including an abstention.
`audit.rs` records only the actor and distinct cited document IDs for the
question. Both writes commit together or the API returns 500. `search.rs`
saves a private snapshot without creating a question event.

Read `backend/README.md` for the event list, failure policy and paging contract.
Imports and uploads are audited on acceptance, not completion. Failed login
emails stay in database details, never in the admin response. Failed audit
writes cannot prevent logout or change a rejected login into a different error.
External document removal cannot roll back with MySQL; retry a pending deletion
if its final transaction fails.

Follow `frontend/src/audit.ts` into `AuditPage.tsx` and `session.ts`. The
read-only page drops prior results during paging. A forbidden audit request
removes admin access in the current view. There is no role polling; a session
change or request must reveal permission loss. New events can shift offset pages.

## Reproduce

Use the S4 setup in the root README for local dependencies and isolated stores.
Build the frontend and serve it with Rust. Start FastAPI with an empty Qdrant
collection and seed an admin. In a separate reader session, try a wrong password,
sign in, search and ask a question. Open History, compare both snapshots to the
responses, then delete them. Open **Audit log** as admin: `login_failed`,
`question_asked` and `history_deleted` remain without email or query text.
Sign out to clear the log.

- `frontend`: `npm ci`, `npm test` (129 passed), `npm run build` (types + Vite).
- `backend`: disposable MySQL and `SQLX_OFFLINE=true`; `cargo fmt --check`,
  `cargo clippy --locked --all-targets -- -D warnings`, `cargo test --locked`
  (126 passed), `cargo build --locked`. Combined `git diff --check` passed.
- Live Edge and API checks with Rust, FastAPI, MySQL and Qdrant: anonymous 401,
  reader 403, admin paging, failed login, exact empty search and abstention
  snapshots, admin 404 on reader entries, owner deletion, retained redacted
  events and logout clearing passed. Test services stopped. No generation was
  needed; the full import, upload and cited-answer journey belongs to #93.
