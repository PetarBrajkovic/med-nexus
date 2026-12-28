# S3 PDF foundations — plan 011, batch 011

Base `31cb83e30ea824e54f3b34c6fb92e70b3035f2d6`. Included #73 `735b848`, #74
`a4110a5`, #75 `99fb078`. None excluded. This is not yet a browser upload flow.

Review corrections: #73 `0dee937` rejects multipart requests without a closing
boundary; #74 `7710b55` rejects plain fields without a filename before storage.
Both regressions reproduced before correction and now return 422. A second review led to
`7962f78` (preserve readable pages on damaged bookmarks) and `7efdabe`
(screen classic and stream cross-reference targets). Both services now reject
attachment parts. Third review: `a46afcb` maps malformed content references to
422; `8d0c28f` uses a bounded structural reader for trailer/catalog checks and
documents retryability. The escaped-name PDF exported by the Rust upload test
also returned 200 and one page reading `Example` over live Python HTTP.
Fourth review: `057e56d` rejects corrupt Flate page streams instead of reporting
blank evidence. `46d1065` checks the page-tree root and records that Multer
uses the last disposition header; Python rejects duplicates.
Fifth review: `19b354f` and `ddf6566` reject damaged page trees before citation
numbering and align missing-MIME suffix handling. Rust caps trees at 64 levels
and 10,000 nodes. Python rejects unsupported page-content filters rather than
silently losing evidence (see fixture notes). Workers separately verified all
three listed PLOS articles through Rust storage and live Python extraction.
Sixth review: `f9a61c3` adds bounded ASCII85 and ASCII85-to-Flate support.
The worker saw five indexing/search failures in a separate Qdrant run; the
full integration Python suite with fresh Qdrant and live extraction passed on
the final Python change. Rust and Solid were unchanged since the combined run.

Seventh review blocked `1777440` on two #73 cases only. `f4b407b` rejects
truncated incremental revisions and corrupt invoked form streams. The parent
verified both fixes (68 PDF tests), reran the full Python suite and live HTTP
checks. No further independent review was dispatched. Rust and Solid unchanged.

Dispatch history: #73 eight runs including the interrupted final correction,
#74 six, #75 one, seven independent reviews. `199024c` replaces this unbounded
process with a fixed dispatch budget and representative acceptance cases.

## Read in ingest order

1. `frontend/src/UploadForm.tsx` and `upload.ts`: one nonempty PDF up to 20 MiB,
   shared visibility, no patient data. Keep the submit callback pending through
   polling, not just HTTP 202. Retry an eligible job by ID rather than resending bytes.
   For #78, when the form accepts a `.pdf` with empty MIME, explicitly set the
   part type to `application/pdf` instead of the browser's `application/octet-stream`.
   Keep server byte checks and test this case from browser to Rust.
2. `backend/src/pdf_upload.rs`, `migrations/0002_pdf_ingest.sql` and `src/db/pdf.rs`
   under `backend/`: screen the file, stage and publish by UUID, commit a queued
   job and pending document, return both IDs. Summary replacement is atomic.
   MySQL and disk cannot commit together: reconcile possible orphan files after
   a crash or ambiguous commit. See `backend/README.md` for retry and read JSON.
3. `ai-service/app/main.py` → `pdf.py`: pypdf extracts original pages, including
   blanks, and optional headings. Cite pages, not section start pages or summaries.
   See `ai-service/tests/fixtures/pdf/README.md` for the three published PLOS
   checks, multi-column limitations and page fallback. No OCR. The file limit
   does not bound expanded content or CPU time.

## Verification and demo

From the respective service directories, follow their READMEs for setup.

- Python 3.14 venv, requirements, `pip check`, `python -m pytest -q` with
  `QDRANT_TEST_URL` on disposable Qdrant: 206 passed. Live Uvicorn multipart
  test: 200 with blank page 2 and Methods on page 3; 422 for malformed,
  blank and encrypted inputs. Try `/pdf/extract` at `/docs` with a public PDF.
- Rust with SQLX_OFFLINE=true and SQLx disposable MySQL grants: `cargo fmt --check`,
  `cargo clippy --all-targets --locked -- -D warnings`, `cargo test --locked`
  passed (95 tests). `cargo test --test pdf_upload` demonstrates registration,
  rollback and summary persistence. Production upload remains 404.
- Frontend `npm ci`, `npm test` (64 passed), `npm exec -- tsc --noEmit` and
  `npm run build` passed. `npm test -- UploadForm.test.tsx` exercises the form.

Next: #76 page-aware indexing and summarization, #77 processing and routes,
#78 browser wiring. No end-to-end upload or browser verification until connected;
#79 checks recovery and original evidence.
