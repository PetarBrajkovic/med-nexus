# MedNexus backend

Rust API service (axum + sqlx + MySQL 8.4).

## Database setup (once)

Create a dedicated MySQL user and database (never use `root` for the app). In `mysql -u root -p`:

```sql
CREATE DATABASE mednexus;
CREATE USER 'mednexus'@'localhost' IDENTIFIED BY '<password>';
GRANT ALL PRIVILEGES ON mednexus.* TO 'mednexus'@'localhost';
GRANT ALL PRIVILEGES ON `\_sqlx\_test\_%`.* TO 'mednexus'@'localhost';
```

The last grant lets `#[sqlx::test]` create and drop its per-test databases (`_sqlx_test_<hash>`) and nothing else.

Then copy `.env.example` to `.env` and set:

```text
DATABASE_URL=mysql://mednexus:<password>@localhost:3306/mednexus
```

Migrations in `migrations/` run automatically at startup; already-applied ones are skipped.

## sqlx-cli

```sh
cargo install sqlx-cli --version 0.9.1 --no-default-features --features mysql,rustls
```

- `cargo sqlx prepare` — after changing any `query!`/`query_as!`, refresh `.sqlx/` (needs the database) and commit it.
- `cargo sqlx migrate add <name>` — new migration. Never edit one that has already been applied and shared.
- `cargo sqlx database reset` — drop, recreate and migrate the local database (development only).

## Building without a database

`.sqlx/` holds the cached query metadata, so `cargo build` works offline. Force it with `SQLX_OFFLINE=true`.

## Checks

```sh
cargo fmt --check
cargo clippy --all-targets -- -D warnings
cargo test
```

`cargo test` needs MySQL running. For tests, override `DATABASE_URL` to a
separate disposable schema (for example, `_sqlx_test_control`), not the app
schema. SQLx records test bookkeeping there and creates throwaway databases
for the individual tests.

## Browser evidence search (#63)

Send `POST /api/search` with `Content-Type: application/json`. Both fields are
required: `query` must contain non-whitespace text and `top_k` must be an integer
from 1 through 20. Extra fields, including `retrieval` and `rerank`, are rejected.

```json
{"query":"metformin gestational diabetes","top_k":8}
```

`200 OK` returns `results` in retrieval order. Each entry is one chunk, so a
single document can appear more than once. Display `text` verbatim as plain text.

```json
{
  "results": [
    {
      "document_id": "6f1c2a9e-3b7d-4c55-9a51-2f0d8e7b1c44",
      "title": "Metformin in gestational diabetes",
      "pmid": "12345678",
      "url": "https://pubmed.ncbi.nlm.nih.gov/12345678/",
      "journal": "Example Journal",
      "year": 2020,
      "text": "The trial compared metformin with insulin.",
      "section": "Abstract",
      "score": 0.87
    }
  ]
}
```

`journal`, `year` and `section` can be `null`. Without a PMID, both `pmid` and
`url` are `null`. Chunks missing their MySQL document are omitted, not replaced.
No matches is a success: `{"results":[]}`.

`422` for invalid input:

```json
{"error":{"code":"bad_request","message":"Invalid request."}}
```

`502` when the AI service returns a server error:

```json
{"error":{"code":"ai_failure","message":"The AI service could not complete the request."}}
```

Other failures use the same envelope: `422` (`ai_rejected`), `502`
(`ai_unavailable`, `ai_invalid_response`), `504` (`ai_timeout`) or `500`
(`internal_error`). Unknown `/api` paths return JSON `404` (`not_found`).
Outside `/api`, browser navigation serves existing files first and falls back
to `index.html` for SPA routes.

## Browser PubMed import (#64)

Send `POST /api/imports/pubmed` with `Content-Type: application/json` and one
of these bodies:

```json
{"pmids":["21645374","18802093"],"similar_per_pmid":2}
```

```json
{"query":"metformin gestational diabetes","max_results":100}
```

Use a nonempty list of PMID strings or a nonblank query with a positive integer
limit. Only PMID imports accept `similar_per_pmid`, an integer from 0 through
4294967295. Omit it or use zero to import only the supplied PMIDs. A positive
value requests up to that many related articles per distinct seed, even for
seeds already indexed. Invalid bodies return `422` (`bad_request`) without a job.

`202 Accepted` returns `{"job_id":42}`. Poll `GET /api/imports/42` while
`status` is `running`. For expansion, `total` stays zero until all seed batches
resolve. It then counts distinct PMIDs across seeds and related articles.
Already indexed articles count as `skipped` and are not fetched again. On
`completed`, check `indexed`, `failed` and `skipped` for partial failures.

`POST /api/imports/42/retry` retries only linked failed or pending documents,
without looking up related articles again. If expansion fails, the job is
`interrupted` with zero total and nothing imported. Retry returns `409`
(`import_unresolved`); submit a new import instead.

## Browser PDF upload

The API implements `POST /api/documents/pdf`. Submit exactly one
multipart field named `file` with `Content-Disposition: form-data` and a
filename: a nonempty PDF of at most **20,971,520 bytes** (20 MiB), with
`Content-Type: application/pdf` on the part. If the part has no
MIME header, the filename must end with `.pdf` (case-insensitive; `.pdf` itself
is allowed). The multipart parser's read budget allows a further 16 KiB for
framing. Axum's multipart parser (Multer 3.1.0) keeps the last value of repeated
part headers, including `Content-Disposition`. Rust validates that effective
value and cannot reject a part solely because it has duplicate headers. Clients
must send only one `Content-Disposition` per part.

Rust checks the PDF header and end marker, then uses Lamina PDF's structural reader
in strict mode (no xref repair) on a blocking thread before writing anything.
It checks the classic xref table or xref stream, the trailer, the catalog and
its page tree. Each `/Pages` node must list nonempty `/Kids` with unique
indirect references to `/Page` leaves or `/Pages` branches. Children must link
back to their parent, and each `/Count` must match the number of descendant
leaves. A genuine blank `/Page` still counts. The walk is limited to 64 levels
and 10,000 total nodes, including the root. The reader separately caps object
nesting at 64 and xref sections at 32; structural stream decoding is limited
to 8 MiB per stream and 16 MiB per reader call. Upload validation does not
decode page content streams or attempt text extraction. Files that need repair,
exceed the structural limits, or require a password can be rejected before
queuing. Python extraction remains authoritative for readability and text
availability.
No patient data, OCR or user-private library: uploaded PDFs go into the shared
knowledge base.

`202 Accepted` (after storage and MySQL commit):

```json
{"job_id":42,"document_id":"95f1a3bf-8f20-47ff-9ad7-9568e25b6dc3"}
```

A rejected file or malformed form returns `422` (`bad_request`); oversize
returns `413` (`upload_too_large`); storage or registration errors return `500`
(`internal_error`). All use the standard `{"error":{"code":"…","message":"…"}}`
envelope. The client filename is display metadata only. Do not send it back
as HTML, use it as a path or include it in diagnostic logs.

### PDF job status and summaries

Poll `GET /api/imports/42`, using the existing job response plus `document_id`,
`document_status`, `retryable` and `error` for PDF jobs only. A single PDF has
`total: 1`, `skipped: 0`. Keep polling while `queued` or `running`; stop on
`completed` or `interrupted`. `finished_at` is `null` until terminal; `started_at` is the
registration timestamp until the worker claims the job. Successful completion
means the summaries are saved; check `failed` even on `completed`.

Example terminal extraction failure (`200 OK`):

```json
{
  "id":42,"kind":"pdf","status":"completed","total":1,
  "indexed":0,"failed":1,"skipped":0,
  "started_at":"2026-07-01T12:00:00Z","finished_at":"2026-07-01T12:00:02Z",
  "document_id":"95f1a3bf-8f20-47ff-9ad7-9568e25b6dc3",
  "document_status":"failed","retryable":false,
  "error":{"code":"pdf_unreadable","message":"Upload a readable PDF with selectable text. OCR is not supported."}
}
```

`document_status` is `pending`, `indexed` or `failed`. `error` is `null` when
no failure is reported. Use Rust-defined safe errors, not upstream error
bodies, local paths or database errors. A missing job returns `404`.

Show Retry only when `retryable` is `true`. Rust sets it for an interrupted job
or a transient terminal failure (e.g. the AI service was unavailable) with a
saved input file. It is `false` for queued, running or successful jobs and
permanent failures (e.g. unreadable PDF, no extractable text or missing saved
file). The browser does not infer retryability from the error message or code.

`POST /api/imports/42/retry` needs no body. Recheck eligibility on the server;
if eligible, requeue the **same** job/document with the saved file and return `202`
with the upload response shape above. Begin polling again. Return `409`
(`job_running`) if queued/running, `409` (`job_not_retryable`) if the job
succeeded or the user must upload a replacement (e.g. unreadable or missing
file), and `404` for an unknown job. Keep PubMed status and retry unchanged.

`GET /api/documents/95f1a3bf-8f20-47ff-9ad7-9568e25b6dc3/summary` returns `200`
with persisted summaries in order, or `404` (`not_found`) when no PDF summary
is available. Label these as generated summaries, not original evidence.

```json
{
  "document_id":"95f1a3bf-8f20-47ff-9ad7-9568e25b6dc3",
  "document_summary":"Example document summary.",
  "section_summaries":[{"title":"Page 1","summary":"Example page summary."}]
}
```

### Worker handoff and storage

- Uploads are stored in `data/uploads`, relative to the backend working
  directory and outside the SPA's static tree.
- Registration writes a `queued` job (`params.document_id`) and a `pending`
  document in one transaction. The staged file is synced and published without
  overwriting an existing file before committing both rows. Restart recovery
  interrupts `running` jobs only; the worker must claim `queued` jobs durably.
- The file and MySQL are not one transaction. Failures before publishing leave
  no committed rows or final file. A crash or ambiguous commit after publishing
  can leave an unreferenced file. Keep the file if the commit outcome is unknown;
  reconcile UUID files against committed rows before deleting them. Recovery
  must also handle committed rows whose file is missing after a host crash.
  A retry after a lost HTTP response can create a separate upload.
- Send the saved bytes to Python `POST /pdf/extract` as multipart `file`.
  For example: `{"page_count":2,"pages":[{"page":1,"text":"Example"},{"page":2,"text":""}],"sections":[]}`.
  Preserve 1-based page numbers and blank pages. An unreadable PDF can return
  Python `422` with `{"detail":"Unreadable PDF"}`; map that to a safe Rust
  failure rather than relaying the body. If reliable sections are unavailable,
  use nonblank pages as the summarization sections.
- `db::pdf::save_summary` replaces ordered section rows and the document summary
  atomically; retries cannot append duplicates. PubMed abstracts skip this path.

To verify uploads and processing, run `SQLX_OFFLINE=true cargo test --test pdf_upload`
from `backend/` with the disposable SQLx test configuration. It exercises the
multipart route, files, registered rows and summary round-trip in disposable
MySQL with a test AI server.

### Reproduce the shared escaped-name fixture

From the worktree root in Git Bash, using the disposable SQLx test configuration
and an isolated `.venv` with the batch's pinned `pypdf==7.4.2`:

```bash
fixture=$(mktemp -d)/escaped.pdf
fixture_windows=$(cygpath -aw "$fixture")
(cd backend && MEDNEXUS_PDF_FIXTURE_OUT="$fixture_windows" SQLX_OFFLINE=true \
  cargo test --test pdf_upload accepts_xref_stream_with_escaped_names)
.venv/Scripts/python - "$fixture_windows" <<'PY'
import sys
from pypdf import PdfReader

pdf = PdfReader(sys.argv[1], strict=True)
assert [page.extract_text().strip() for page in pdf.pages] == ["Example"]
PY
```

The Rust test constructs the PDF, posts it to the upload route,
and compares the stored bytes with the exported fixture. The PDF uses escaped
names in the xref stream dictionary (`/Ty#70e/X#52ef`) and contains one synthetic
page. No Python server or live application database is needed.

## Browser sessions

`POST /api/register` and `POST /api/login` use `Content-Type: application/json`
with the same body:

```json
{"email":"reader@example.org","password":"example phrase"}
```

Send only `email` and `password`; a `role` field is rejected. Registration always
creates a `user`. Rust trims and lowercases email, requires a nonempty local part
and domain with one `@` and no whitespace or control characters, and limits it to
254 characters. Case variants are duplicates. Registration requires 12–128
Unicode characters in the password, with no composition rules. Passwords are
used exactly as provided and stored only as salted Argon2id hashes. Invalid login
credentials return the same message: `Wrong email or password`.

Register returns `201` and does not sign in. Login returns `200` with
`{"email":"reader@example.org","role":"user"}` and a session cookie. `GET /api/me`
returns the same profile, with the current role from MySQL. `POST /api/logout`
takes no body and returns `204`, deleting the session and clearing the cookie.
Protected routes return `401` without a valid session. Ordinary users can search,
ask, upload PDFs, read summaries and poll or retry PDF jobs. PubMed import, status
and retry require an admin (`403` otherwise). Both retry routes are bodyless and
keep the original job's `started_by`; PDF documents also keep their `uploaded_by`.
Health and SPA routes remain public.

Use the same origin in the browser and preserve `Origin` through the Vite proxy.
Mutations (including uploads) require an exact trusted `Origin`. By default Rust
trusts its HTTP bind address, plus the `localhost` alias and `localhost:5173` /
`127.0.0.1:5173` for Vite when bound to loopback. Set `TRUSTED_ORIGINS` to replace
those defaults for a different browser origin or Vite port. Use comma-separated
origins with no path or trailing slash. For an HTTPS deployment, list only HTTPS
origins so the cookie is also marked `Secure`.

The cookie is `HttpOnly` and `SameSite=Lax`. Login rotates its opaque ID. Session
activity on protected API routes refreshes the eight-hour idle timeout in MySQL
and in the cookie, even if the request returns a server error. If MySQL cannot
refresh the session, the server error is returned unchanged and the cookie is not
renewed. Expired or revoked sessions are not revived. A CLI client must supply
`Origin` on mutations and use a cookie jar for login and subsequent requests. For example:

```sh
base=http://127.0.0.1:3000
# Use a disposable demo account; do not put a real password in shell history.
curl -c cookies.txt -H "Origin: $base" -H "Content-Type: application/json" \
  -d '{"email":"reader@example.org","password":"example phrase"}' "$base/api/login"
curl -b cookies.txt -c cookies.txt "$base/api/me"
```

To bootstrap the first admin, set both `ADMIN_SEED_EMAIL` and
`ADMIN_SEED_PASSWORD` before startup. The same email and password rules apply.
In the backend's private `.env`, use literal single quotes around the password:

```dotenv
ADMIN_SEED_EMAIL=读者@example.org
ADMIN_SEED_PASSWORD='  example $WORD phrase  '
```

This synthetic password includes two spaces at each end and the literal
`$WORD`. `dotenvy` can expand dollar references in unquoted or double-quoted
values; use single quotes to preserve both dollar references and spaces.
Alternatively, supply both variables directly in the backend process environment
(for example, through a service manager), especially if the password contains a
single quote. Pass the exact value without adding quote characters or letting
shell syntax expand it. Process environment variables take precedence over `.env`.

The seed runs after migrations and before serving; with both values unset or
empty it does nothing. If the address already belongs to a normal user, startup
fails without modifying that user; choose an unused address. Once seeding
succeeds (or an admin already exists at the configured seed attempt), later starts
do not create another admin, reset credentials or restore a demoted role. Remove
both seed variables from whichever source you used after setup. Setting only one
is a startup configuration error.

To verify locally, run
`SQLX_OFFLINE=true cargo test --test identity` with a disposable MySQL test
configuration. The upgrade test starts from the S3 migrations. The restart test
starts the backend with a literal password from `.env` and a Unicode email,
verifies the credentials through Rust authentication, and then restarts with
changed process environment values. It keeps the HTTP port occupied so the
backend cannot serve requests.

## Private history and admin audit (R30 / F12)

A successful `POST /api/search` or `POST /api/answer` saves the request text and
final browser response for the signed-in owner, including empty searches and
abstentions. `GET /api/history/{id}` reads that snapshot without re-running the
request; it is unchanged if a source document is deleted. Admins cannot see or
delete another user's history. `DELETE /api/history/{id}` removes the owner's
snapshot, not its audit trail.

`GET /api/audit?page=1&page_size=20` is admin-only. Omitted parameters default to
`1` and `20`. Page must be a positive integer; page size must be 1–100. Items are
newest first, with descending numeric ID breaking timestamp ties. `has_more`
indicates another page; pages past the end are empty.

```json
{
  "items": [
    {"id":"42","action":"history_deleted","actor_user_id":"3","target_type":"search_history","target_id":"7","created_at":"2026-07-01T12:00:00Z"},
    {"id":"41","action":"login_failed","actor_user_id":null,"target_type":null,"target_id":null,"created_at":"2026-07-01T11:59:00Z"}
  ],
  "has_more": false
}
```

IDs are strings when present; timestamps are UTC RFC3339. Actor and target
fields may be `null`. The API never returns audit details, emails, query text,
or evidence text. It returns the usual JSON error envelope: `400 bad_request`
for invalid paging, `401 unauthorized` without a session, and `403 forbidden`
for a non-admin.

Actions are `registered`, `logged_in`, `login_failed`, `logged_out`,
`pubmed_imported`, `pdf_uploaded`, `question_asked`, `user_promoted`,
`document_deleted`, and `history_deleted`. Imports and uploads are recorded when
accepted, not at background completion or retry. `question_asked` is recorded
for completed answers (including abstentions), with only distinct cited
**document IDs** in database details; searches only create private snapshots.
For rejected credentials, the submitted email is kept only in database details
with a null actor. Passwords and query text never enter the audit log.

If a required snapshot or audit write fails, the API returns a generic `500`
instead of reporting success. Answers commit the snapshot and audit together;
registration, promotion, job creation/upload and deletions commit the MySQL
change and audit together. If the final document deletion transaction fails,
the row remains marked for deletion and the admin can retry even if the vectors
or file are already gone. Sign-in requires the audit write before rotating the
session. Rejected credentials still receive the same generic `401`, and logout
still revokes the session, if their audit writes fail; those failures are logged
without sensitive fields.

To demo: sign in as a user, search and ask a question, and reopen the saved
entries in History. A separate admin session can read Audit, not the user's
snapshots. Delete a cited document as admin and reopen the user's saved answer;
the original quote remains. Delete the snapshot as its owner and refresh Audit
to see the deletion events and the earlier question event.
