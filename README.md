# MedNexus

Search medical literature locally. Import PubMed abstracts, ask a question and
read the original passages alongside their sources. MedNexus supports clinical
judgment; it does not diagnose.

## Run locally on Windows

1. Start MySQL 8.4 and Qdrant. [Configure the Rust API](backend/README.md).
2. [Start the Python search service](ai-service/README.md). Ollama isn't needed for search.
3. [Build the Solid frontend and start Rust](frontend/README.md), then open <http://127.0.0.1:3000>.

[Run the browser test with disposable data](docs/s1-smoke.md#run-on-windows)

## S2 browser smoke: cited answers and Ollama recovery

Run [#72](https://github.com/PetarBrajkovic/med-nexus/issues/72) in Windows Git
Bash from a clean checkout. Use the [S1 prerequisites](docs/s1-smoke.md#run-on-windows),
including a privately configured Windows User `NCBI_EMAIL`, plus native Ollama
and an existing model cache containing `medgemma2:e4b-q4_K_M`. No PQA-L download
is needed. Leave ports `13306`, `16633`, `16634`, `18106`, `13106` and `21434`
free. **Do not stop your usual Ollama on `11434`** or point the runner at existing
MySQL or Qdrant stores.

```bash
(
  set -euo pipefail
  scratch=$(mktemp -d)
  printf 'S2 setup scratch: %s\n' "$scratch"
  rust_target=$(cygpath -am "$scratch/rust-target")
  (cd frontend && npm ci && npm test && npm run build)
  (cd backend && SQLX_OFFLINE=true cargo build --locked --target-dir "$rust_target")
  py -3.14 -m venv "$scratch/venv"
  pyexe="$scratch/venv/Scripts/python.exe"
  "$pyexe" -m pip install --only-binary=:all: -r ai-service/requirements.txt \
    playwright==1.66.1 PyMySQL==1.2.4 pywin32==312 psutil==7.2.2
  "$pyexe" -m pip check

  gh release download v1.20.0 -R qdrant/qdrant \
    -p qdrant-x86_64-pc-windows-msvc.zip -D "$scratch"
  unzip -q "$scratch/qdrant-x86_64-pc-windows-msvc.zip" -d "$scratch"
  "$pyexe" -u scripts/s2-smoke/test_run.py -v
  "$pyexe" -u scripts/s2-smoke/verify.py --headed \
    --mysql-bin 'C:/Program Files/MySQL/MySQL Server 8.4/bin' \
    --qdrant "$(cygpath -am "$scratch/qdrant.exe")" \
    --backend "$rust_target/debug/backend.exe" \
    --ollama "$(cygpath -am "$LOCALAPPDATA/Programs/Ollama/ollama.exe")" \
    --model-cache "$(cygpath -am "$HOME/.ollama/models")"
)
```

Adjust executable and cache paths for non-default installations. Allow a few GB
for the temporary model copy. The runner copies only the selected tag and its
blobs; it does not pull models or write to the original Ollama cache. It reuses
S1's loopback stores, Qdrant ownership relay, and Windows Job Object cleanup.
Python's Ollama address is fixed in production, so the S2 launcher sets only that
address before importing the real app. No browser intercept, stub or fixture
supplies any live answer. Use the runner's sanitized output; do not enable raw
traces or print the NCBI setting.

**What to watch in Edge:**

1. **PubMed import** → **PMID list**, `10808977 21645374`, zero similar articles.
   Both must be indexed. Open **Ask a question** and submit “Can tailored
   interventions increase mammography use among HMO women?”
2. Under **Original evidence**, each quote must match the stored Qdrant payload
   exactly by `(document_id, chunk_index)`. Click the inline and finding markers:
   focus must land on the matching evidence heading. Follow the displayed
   `PMID 10808977` link; the browser must render the PubMed article title and
   PMID, not just reach the URL. The runner checks MySQL title and PMID separately.
3. Ask “What was the effect of hearing aids on tinnitus severity?” Expect
   **Insufficient evidence** with non-empty retrieved evidence below the
   provisional cutoff, no answer and no citations.
4. The runner stops only disposable Ollama and reserves its port without
   listening. The supported question should now show a clean `502 ai_failure`,
   not an abstention, while **Evidence search** in a second tab still finds
   `10808977`. It restarts Ollama on the same port and resubmits the retained
   question. The cited answer must return before the runner tears down its stack.

Ollama uses a 4,096-token context (3,584 input, 512 reserved output) and the
cutoff is `0.0` on the raw reranker score scale. The runner logs the exact model
tag, installed digest prefix, server version and browser request timings. This
is a wiring check, not a latency benchmark or an accuracy claim; calibration
and claim-support evaluation belong to S6.

Exit zero requires all checks, including source rendering and recovery. If
PubMed serves a challenge, report the navigation and the missing article as an
external failure; do not bypass the challenge. An interactive source check can
be recorded separately. Owned services and stores are cleaned up on failure too;
follow the [S1 cleanup guidance](docs/s1-smoke.md#isolation-and-cleanup) if a
path is retained. Delete the printed build/setup scratch separately when done.

### Recorded live run for #72

Headed Edge 159.0.4402.78; Ollama 0.40.16, digest `9f2540124fb2`.
Timings are from browser submit to HTTP response, except where noted.

| Check | Result |
| --- | --- |
| Import | Both abstracts indexed, four stored chunks, 3.51 s through job completion |
| Supported answer | `200` in 9.56 s; four exact quotes and six marker targets verified; `[1]` cited chunk 0 of PMID `10808977` |
| PubMed source | Canonical URL and HTTP `200` in 0.34 s; Edge showed a challenge, not the expected article after 15.35 s. Source rendering remains unverified. |
| Weak evidence | `200` abstention in 1.05 s; four retained chunks, best raw score `-10.195` |
| Ollama stopped | `502 ai_failure` in 3.09 s; no stale evidence; search returned `200` in 1.08 s and showed the expected PMID |
| Restored | Ollama ready in 2.10 s; retry returned `200` in 7.78 s with all quotes and marker targets verified again |

The run exited `1` for source rendering only. All disposable processes and
stores were removed; the normal Ollama listener was untouched.

## S3 browser smoke: PDF provenance and restart recovery

Run [#79](https://github.com/PetarBrajkovic/med-nexus/issues/79) in Windows Git
Bash with the S2 prerequisites above, including the privately configured Windows
User `NCBI_EMAIL` and a cached `medgemma2:e4b-q4_K_M`. This run generates its own
PDFs; no external PDF, patient data, or PQA-L download is needed. Leave ports
`13306`, `16633`, `16634`, `18106`, `13106` and `21434` free. Do not stop your
usual services or point the runner at existing MySQL or Qdrant stores.

```bash
(
  set -euo pipefail
  scratch=$(mktemp -d)
  printf 'S3 setup scratch: %s\n' "$scratch"
  rust_target=$(cygpath -am "$scratch/rust-target")
  (cd frontend && npm ci && npm test && npm run build)
  (cd backend && SQLX_OFFLINE=true cargo build --locked --target-dir "$rust_target")
  py -3.14 -m venv "$scratch/venv"
  pyexe="$scratch/venv/Scripts/python.exe"
  "$pyexe" -m pip install --only-binary=:all: -r ai-service/requirements.txt \
    playwright==1.66.1 PyMySQL==1.2.4 pywin32==312 psutil==7.2.2
  "$pyexe" -m pip check

  gh release download v1.20.0 -R qdrant/qdrant \
    -p qdrant-x86_64-pc-windows-msvc.zip -D "$scratch"
  unzip -q "$scratch/qdrant-x86_64-pc-windows-msvc.zip" -d "$scratch"
  "$pyexe" -u scripts/s3-smoke/test_verify.py -v
  "$pyexe" -u scripts/s3-smoke/verify.py --headed \
    --mysql-bin 'C:/Program Files/MySQL/MySQL Server 8.4/bin' \
    --qdrant "$(cygpath -am "$scratch/qdrant.exe")" \
    --backend "$rust_target/debug/backend.exe" \
    --ollama "$(cygpath -am "$LOCALAPPDATA/Programs/Ollama/ollama.exe")" \
    --model-cache "$(cygpath -am "$HOME/.ollama/models")"
)
```

**What to watch in Edge:**

1. **PDF upload** submits an original, fictional survey: three physical pages,
   selectable English text on pages 1 and 3, and a blank page 2. After Qdrant
   has both original chunks and Rust still reports the job as running, the
   runner stops only its Rust process. In the same tab, expect **PDF processing
   was interrupted** (if a poll failed, the runner clicks **Check status**).
2. **Retry PDF processing** must reuse the same job and document UUID. Both
   Qdrant inventories must contain exactly two points, with the same chunk
   identities and original page text. The document summary and the **Page 1**
   and **Page 3** summaries must match MySQL. The runner restarts Rust again
   after completion and reads the same summaries through Rust and MySQL.
3. **Evidence search** and **Ask a question** use “How many blue trail markers
   did the fictional Cedar Trail survey record?” Search must show the verbatim
   third-page text on a **Page 3** card. In the answer, the runner clicks an
   inline citation and checks that focus lands on the evidence for that exact
   source chunk, with **Page: 3** and the original quote, not a summary. This
   checks provenance, not navigation into a PDF viewer.
4. An actual image-only PDF is accepted for background processing (`202`),
   then fails as non-retryable `pdf_unreadable`, with no new points or summaries.
   Finally, PubMed imports PMID `21645374` while only disposable Ollama is
   stopped. The abstract indexes with no document or section summaries; the
   PubMed worker calls indexing, not summarization. Ollama is restored and
   its model readiness rechecked before teardown.

The runner reuses the S1/S2 isolation: owned loopback processes and a fresh
MySQL schema, Qdrant store, copied model and uploads directory under its private
temporary workspace. No browser routes or upstream responses are mocked. Use
sanitized output; do not print environment values or enable raw traces. Exit
zero means every check and teardown passed. Only owned process jobs are drained;
then the runner removes the temporary stores, including its uploaded PDFs.
Follow the [S1 cleanup guidance](docs/s1-smoke.md#isolation-and-cleanup) if a
workspace is retained. Delete the printed setup scratch separately once the
run has exited. Do not evict a listener to free a port.

**Limits.** The smoke covers interruption after indexing, not every possible
crash point. Missing that brief real-service window fails the smoke; it does
not demonstrate broken recovery. The extractor requires a supported, unlocked
PDF with a text layer (20 MiB upload limit). Page numbers are physical,
one-based PDF pages, not printed labels. Blank pages retain their place but
are not indexed or summarized. Section detection is best effort; this fixture
uses page summaries. Complex reading order, tables, equations, and embedded
fonts were not tested here; do not assume extracted text reproduces their
visual layout. OCR is out of scope. Timings are a single local smoke run,
not a throughput or summary-quality benchmark; long documents may hit the
15-minute summarization deadline.

### Recorded live run for #79

Headed Edge 159.0.4402.78; Ollama 0.40.16, model digest `9f2540124fb2`.
Job times include browser polling; search and answer times end at the HTTP response.

| Check | Result |
| --- | --- |
| Upload and interruption | `202` in 0.03 s; stopped Rust at 0.46 s with both points present; same job showed `interrupted` in Edge at 3.47 s |
| Retry and persistence | `202` in 0.02 s; completed in 3.08 s; Qdrant stayed at 2 points; all 3 generated summaries matched MySQL and survived a second Rust restart |
| Search and citation | Search `200` in 1.30 s; answer `200` in 1.01 s; inline `[1]` focused original chunk 1, physical page 3 |
| Image-only PDF | `pdf_unreadable` after 3.40 s; no retry, new points, or summaries |
| PubMed control | 1 abstract indexed in 3.42 s with Ollama stopped, 2 abstract points, no summaries; disposable Ollama ready again in 2.00 s |
| Cleanup | Exit `0`; owned process jobs drained and disposable stores removed; no smoke listeners remained |

Four smoke unit tests and 81 frontend tests passed; the frontend and Rust
builds and Python dependency check passed. No product defect reproduced in
these cases.

## S4 browser smoke: sessions, roles and cross-store deletion

Run [#87](https://github.com/PetarBrajkovic/med-nexus/issues/87) in Windows Git
Bash with the S2 prerequisites above: Edge, native services, cached
`medgemma2:e4b-q4_K_M`, and a privately configured Windows User `NCBI_EMAIL`.
The run uses one public PubMed abstract and a generated fictional PDF, not
patient data. Leave `13306`, `16633`, `16634`, `18106`, `13106` and `21434`
free. Do not stop your normal services or point the smoke at existing stores.

From the repo root (adjust executable paths if needed):

```bash
(
  set -euo pipefail
  export PYTHONDONTWRITEBYTECODE=1
  scratch=$(mktemp -d)
  printf 'S4 setup scratch: %s\n' "$scratch"
  rust_target=$(cygpath -am "$scratch/rust-target")
  (cd frontend && npm ci && npm test && npm run build)
  (cd backend && SQLX_OFFLINE=true cargo build --locked --target-dir "$rust_target")
  py -3.14 -m venv "$scratch/venv"
  pyexe="$scratch/venv/Scripts/python.exe"
  "$pyexe" -m pip install --only-binary=:all: -r ai-service/requirements.txt \
    playwright==1.66.1 PyMySQL==1.2.4 pywin32==312 psutil==7.2.2
  "$pyexe" -m pip check
  "$pyexe" -u scripts/s4-smoke/test_verify.py -v
  "$pyexe" -u scripts/s4-smoke/verify.py --headed \
    --mysql-bin 'C:/Program Files/MySQL/MySQL Server 8.4/bin' \
    --qdrant 'C:/Aplikacije/qdrant-x86_64-pc-windows-msvc/qdrant.exe' \
    --backend "$rust_target/debug/backend.exe" \
    --ollama "$(cygpath -am "$LOCALAPPDATA/Programs/Ollama/ollama.exe")" \
    --model-cache "$(cygpath -am "$HOME/.ollama/models")"
)
```

**What to watch in Edge and the smoke output:**

1. One browser context registers a reader, gets `401` for a wrong password,
   then signs in and uploads the PDF. A separate context signs in as the seeded
   admin and finds the reader's verbatim Page 3 quote in **Evidence search**.
   The admin can read the same generated summary as MySQL stores.
2. The reader sees **Access denied** on **PubMed import** and **Administration**.
   Cookie-bearing API checks distinguish `403 forbidden` from `403 untrusted_origin`:
   import, promotion and deletion must not change users, jobs, document rows,
   section summaries, disk uploads or Qdrant points. A foreign-origin PDF upload
   and logout also fail; foreign writes leave the session unchanged. The seeded
   admin then imports PMID `21645374` from PubMed and the reader cannot poll its job.
3. The admin confirms **Promote to admin**. The reader's very next `/api/me`
   reads `admin` using the same cookie and MySQL session. Reload to see the
   admin UI. After **Log out**, both the browser cookie and MySQL session row
   are gone. An independent client sends the old cookie to `/api/me` and to
   DELETE the still-present PDF; both return `401` with no change to the library.
4. The seeded admin remains signed in and confirms **Delete document** for that
   PDF. Check that precisely the PDF's MySQL row and sections, original file
   and Qdrant chunks disappear. The unrelated PubMed row and chunks are unchanged,
   and a new search still returns verbatim evidence from the abstract.

The runner reuses S1/S2's owned loopback processes, Qdrant relay and Windows Job
Object cleanup. A fresh schema, Qdrant collection, uploads directory and copy of
one cached Ollama model live in a separate runner workspace. The browser uses
real sessions and the API probes use only disposable credentials; no response
is mocked. Do not enable raw traces, dump cookies, or print environment values.
Exit zero requires both acceptance and cleanup. On failure, the runner still
closes Edge and drains its service jobs. Follow the
[S1 cleanup guidance](docs/s1-smoke.md#isolation-and-cleanup) if a workspace
is retained. Once the runner has exited, remove the printed setup scratch
separately. No normal services need restarting. If PubMed is unavailable, the
smoke cannot pass; retry only after service and cleanup are confirmed.

**Limits.** The smoke uses one supported text PDF and one PMID. It checks a
foreign `Origin` at the server with cookies attached, not browser CORS policy.
It does not inject failures during deletion or measure idle expiry, concurrent
writes, or a general security hardening matrix. Timings are local demo timings,
not performance targets.

### Recorded live run for #87

Headed Edge 159.0.4402.78 against disposable MySQL, Qdrant, Python, Rust and
Ollama. The final run exited `0` in 24.68 s including startup and cleanup.

| Check | Result |
| --- | --- |
| Registration and login | `201` in 0.39 s; wrong password `401` in 0.28 s; reader and admin sign-ins `200` in 0.29 s each |
| Shared PDF | Upload `202` in 0.03 s; admin readback and verbatim search evidence verified 7.94 s after submission |
| Denials and admin import | All eight denied writes `403` in under 0.01 s each without domain-store changes; admin imported one abstract in 3.44 s |
| Promotion and revocation | Promote `204` in 0.04 s; next profile was admin on the same cookie; logout `204` in 0.02 s; both old-cookie replays `401` in 0.04 s total |
| Deletion | `204` in 0.05 s; MySQL, disk and Qdrant verified; preserved abstract returned by search in 0.59 s |
| Cleanup | Process jobs drained, disposable stores removed, no smoke listeners left |

Five S4 runner tests, 111 frontend tests, both builds and `pip check` passed.
The focused Rust command `cargo test --locked --test identity --test http --test admin`
passed 38 tests with `SQLX_OFFLINE=true` and a separate disposable MySQL instance.
No product defect reproduced in the covered cases.

## S5 browser smoke: private history and audit retention

Run [#93](https://github.com/PetarBrajkovic/med-nexus/issues/93) from the repo
root in Windows Git Bash with the [S4 prerequisites](#s4-browser-smoke-sessions-roles-and-cross-store-deletion).
Use the native services, Edge, cached `medgemma2:e4b-q4_K_M` and the locally
configured Windows User `NCBI_EMAIL`. The run uses generated accounts, one
public PubMed abstract (PMID `10808977`) and the fictional S3 Cedar Trail PDF.
Leave `13306`, `16633`, `16634`, `18106`, `13106` and `21434` free. Never point
this run at your regular MySQL, Qdrant, uploads or Ollama stores.

```bash
(
  set -euo pipefail
  export PYTHONDONTWRITEBYTECODE=1
  scratch=$(mktemp -d)
  printf 'S5 setup scratch: %s\n' "$scratch"
  rust_target=$(cygpath -am "$scratch/rust-target")
  (cd frontend && npm ci && npm test && npm run build)
  (cd backend && SQLX_OFFLINE=true cargo build --locked --target-dir "$rust_target")
  py -3.14 -m venv "$scratch/venv"
  pyexe="$scratch/venv/Scripts/python.exe"
  "$pyexe" -m pip install --only-binary=:all: -r ai-service/requirements.txt \
    playwright==1.66.1 PyMySQL==1.2.4 pywin32==312 psutil==7.2.2
  "$pyexe" -m pip check
  "$pyexe" -u scripts/s5-smoke/test_verify.py -v
  "$pyexe" -u scripts/s5-smoke/verify.py --headed \
    --mysql-bin 'C:/Program Files/MySQL/MySQL Server 8.4/bin' \
    --qdrant 'C:/Aplikacije/qdrant-x86_64-pc-windows-msvc/qdrant.exe' \
    --backend "$rust_target/debug/backend.exe" \
    --ollama "$(cygpath -am "$LOCALAPPDATA/Programs/Ollama/ollama.exe")" \
    --model-cache "$(cygpath -am "$HOME/.ollama/models")"
)
```

1. In separate Edge sessions, register the reader, reject a wrong password,
   then sign in as reader and as seeded admin. The admin imports the PMID and
   the reader uploads the PDF. Ask one supported question per source. Follow
   the PubMed answer's evidence markers and check its canonical source link;
   the PDF answer's marker must focus the original Page 3 passage.
2. In **Search history**, each person sees only their own saved answer. Direct
   GET list/detail checks compare the saved response to the original. Both
   cookie-bearing cross-owner GET and DELETE requests return `404`, including
   the admin against the reader's row. The foreign browser route shows no
   question, evidence or delete control; the owners' snapshots remain intact.
3. As admin, delete the PDF from the shared knowledge base. Verify its MySQL
   document and sections, upload file and Qdrant points are gone, while the
   PubMed document remains. As reader, reopen the saved result and click its
   marker again: the same response, original quote and page still appear.
4. Delete the reader's saved result in the browser and the admin's via the API.
   Both entries disappear; the failed-login and question events keep the same
   IDs and contents in MySQL. Question details contain only cited document
   IDs. Failed-login details keep the submitted test email **in MySQL only**.
   **Audit log** exposes no credentials, email, question, answer or evidence
   text in the admin UI or API. The runner matches each action, actor and
   target to the smoke journey rather than trusting the stored values.
   Anonymous and reader audit reads return `401` and `403` with only the
   expected error envelope and show no audit records in Edge.

The runner starts and stops only its disposable services; normal services and
configuration stay untouched. It suppresses raw exception diagnostics to avoid
printing form contents, cookies or query bodies. Do not enable raw browser or
HTTP traces. Exit zero requires acceptance and cleanup. If startup, PubMed,
generation or a check fails, let teardown finish, confirm the smoke listeners
are closed, then rerun from a fresh stack after resolving the failure. Follow
[S1 cleanup guidance](docs/s1-smoke.md#isolation-and-cleanup) if stores are
retained. Remove the printed setup scratch separately after all commands exit.
This is a two-account, two-source smoke, not an audit pagination, concurrent
session, retention-duration or outage-injection test.

### Recorded live run for #93

Headed Edge 159.0.4402.78 with disposable MySQL, Qdrant, Python, Rust and
Ollama. The final run exited `0` in 31.30 s, including startup and cleanup.

| Check | Result |
| --- | --- |
| Separate sessions | Registration `201`; wrong password `401` with no cookie; reader and admin logins `200` on distinct sessions (1.44 s total) |
| Import, upload and answers | PubMed indexed in 3.42 s; PDF indexed and summary saved in 6.48 s; cited answers `200` in 6.10 s and 1.96 s respectively |
| Private history | Two owner-only lists and exact detail snapshots; both directions of foreign GET and DELETE returned `404` without changing the snapshots (0.24 s) |
| Saved evidence after source deletion | Document deletion `204`; MySQL, disk and Qdrant verified; reader reopened the exact Page 3 quote (0.19 s total) |
| History deletion and audit | Both owner deletes `204`; failed login and both question events retained; redacted admin API and UI verified; anonymous `401` and reader `403` (0.19 s) |
| Cleanup | Process jobs drained, disposable stores removed and all smoke listeners closed; normal services untouched |

Five S5 runner tests, 129 frontend tests, both builds and `pip check` passed.
The focused Rust command `cargo test --locked --test history --test audit`
passed nine tests with `SQLX_OFFLINE=true` and separate disposable MySQL.

**Recovery.** Earlier attempts cleaned up before retry. The verifier was fixed
first to poll the import with the admin browser session and then to compare
MySQL audit timestamps in UTC, as used by the API. No live check was relaxed.

**Application defects.** None reproduced in the covered cases. The smoke
depends on live PubMed and a local model producing cited answers; an upstream
failure or abstention in either supported case fails the run rather than
substituting data or an answer.

## Roadmap

| Checkpoint | Status |
| --- | --- |
| [S1 · PubMed import and search](https://github.com/PetarBrajkovic/med-nexus/milestone/1) | Complete |
| [S2 · Answers with citations](https://github.com/PetarBrajkovic/med-nexus/milestone/2) | Next |
| [S3 · PDF uploads and summaries](https://github.com/PetarBrajkovic/med-nexus/milestone/3) | Planned |
| [S4 · Accounts and permissions](https://github.com/PetarBrajkovic/med-nexus/milestone/4) | Planned |
| [S5 · Search history and audit log](https://github.com/PetarBrajkovic/med-nexus/milestone/5) | Planned |
| [S6 · Evaluation](https://github.com/PetarBrajkovic/med-nexus/milestone/6) | Planned |
| [Final verification](https://github.com/PetarBrajkovic/med-nexus/issues/103) | Planned |

[Batch plan](https://github.com/PetarBrajkovic/med-nexus/issues/7) · [Project plan](docs/PLAN.md) · [Architecture decisions](docs/adr/)
