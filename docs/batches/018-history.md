# Batch 018 — private history and audit storage

Planned row 018, base `0fda3b5`, integration `e34d85a`. #88 `4150032`,
#89 `74d98d1`, #90 `28ab66a`. Nothing excluded. One initial worker per
issue and one combined review at submission; no corrections or recheck.

## Follow a saved result

Start with `backend/migrations/0006_search_history.sql` and `backend/src/history.rs`.
`append` saves the final response JSON, not a pointer to a live source. This
costs storage but preserves the exact evidence even after document deletion.
List reads omit response bodies and use newest timestamp then ID, with one
extra row to detect another page. Each query uses the session owner, including
for admins. Missing and foreign entries both return 404.

Follow `frontend/src/history.ts` into `HistoryPage.tsx`. Saved results reuse
the live response parsers, `EvidenceList` and `AnswerPanel`, not the requests.
Changing accounts unmounts the private views. Offset pages can shift on inserts.

Separately, `backend/src/audit.rs` and migration 0007 keep actor and target IDs
without foreign keys. Typed events limit stored details: cited IDs rather than
question text, submitted email only for anonymous failed login per #15. Do not
expose that email in the admin UI. Append-only is an application interface, not
protection against a database administrator. The standalone audit test imports
the module until #91 registers it, wires recording and adds admin reads. #92
adds the audit UI; #93 verifies the full journey. New queries do not yet create
history rows.

## Verify and demo

Use the backend README's disposable MySQL setup with `SQLX_OFFLINE=true`.
In `backend`, `cargo fmt --check`, `cargo clippy --locked --all-targets -- -D warnings`,
`cargo test --locked` (123 passed) and `cargo build --locked` passed. Focus on
`tests/history.rs` (3) and `tests/audit.rs` (4) for isolation, retained snapshots,
safe event fields and retention. In `frontend`, `npm ci`, `npm test` (119 passed)
and `npm run build` including type checking passed. `git diff --check` passed.

Live check: serve the built SPA through Rust on a fresh local MySQL schema.
Seed an admin, insert a PDF document and a `search_history` row for that admin
(kind `search`, abstained false, response matching the search example in
`backend/README.md` with that document ID), then delete the document row.
In Edge, a separate reader session saw no entries and got 404 for GET and
DELETE on the admin's ID. The admin opened `/history`, selected the question,
saw the saved quote without the AI service running and confirmed deletion.
GET then returned 404 and MySQL had zero history rows. Test services stopped.

## Review correction

Review of `15cc9a9` blocked #90: tab one still showed a private passage after
tab two logged out and signed in as a different account. Reproduced in Edge.
Correction `d76dba3` sends a data-free BroadcastChannel notification on login
and logout. `frontend/src/session.ts` clears protected views before refreshing
identity. Repeated the switch in two Edge tabs sharing cookies: the first tab
showed the new identity without the prior question or quote. Switching back,
reopening and deleting passed, as did the original cross-owner API checks.
Frontend tests now 121 passed, including open and pending history regressions;
type check, production build and diff check passed. Rust unchanged (123 passed).
Dispatch including focused recheck: three initial workers, one #90 correction,
one full review and one recheck (6/8). No other findings.
