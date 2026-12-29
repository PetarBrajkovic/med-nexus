# S3 PDF ingest — plan 012, batch 012

Base `b40a7fd9f31a07c66934086fa17a7e38eb2f4816`. #76 `b9feb84`, #77
`da89f7b`, #78 `1365159`. No exclusions. One worker each, one combined review
(blocked `0ae55c4` on lost page location), one correction each for #77
`18dbd65` and #78 `c7185ae`, one focused recheck allocated (7/8 calls). #79 remains separate.

## Trace and demo

Follow the service READMEs for local setup, with disposable MySQL, Qdrant and
the selected Ollama model. Build the Solid app and serve it from Rust. The
upload and worker routes described as forthcoming in backend/README.md are
now active. Visit `/upload` and choose a public selectable-text PDF, not
patient data. All users share the library. No OCR.

1. `frontend/src/UploadPage.tsx`, `upload.ts` and `UploadForm.tsx` submit one
   file, poll until terminal and distinguish generated summaries from evidence.
   Check status resumes polling; Retry reuses a saved file only when eligible.
   Navigating away stops tracking, not ingestion.
2. `backend/src/pdf_ingest.rs` and `backend/src/db/pdf.rs` claim queued
   PDFs, call extract, index and summarize, then commit summaries and completion
   together. One Rust process; startup interrupts running jobs. Replay uses the
   same UUID to replace points. A summary failure can follow successful indexing.
3. `ai-service/app/summarization.py` splits oversize inputs and reduces outputs
   sequentially within 3,584 input tokens. Use reliable sections or nonblank
   pages; search indexes original pages only. PubMed bypasses summarization.
   Long documents can exceed the 15-minute deadline. The Python worker timed
   three-page PLOS DOI 10.1371/journal.pcbi.1003506 at 12.09 s then 5.63 s for
   summaries and verified 15 original chunks. Not a quality benchmark.

## Combined checks

- Python 3.14 venv, `pip check`, `python -m pytest -q` with `QDRANT_TEST_URL`
  on disposable Qdrant: 221 passed.
- `SQLX_OFFLINE=true`, `cargo fmt --check`, `cargo clippy --all-targets --locked
  -- -D warnings`, `cargo test --locked` (100 passed with SQLx disposable MySQL
  and wiremock), `cargo build --locked` passed.
- `npm ci`, `npm test` (81 passed after correction), `npm exec -- tsc --noEmit`, `npm run build`
  and `git diff --check` passed.
- Edge, Rust, Python, disposable S1 smoke stores and live MedGemma: upload a
  three-page test PDF without headings, blank page 2, empty browser MIME.
  HTTP 202, completion in 9.6 s, displayed document and two page summaries
  matched persisted readback. Both search APIs returned the exact page 3
  quote. Python `/search` reported page 3; Rust `/api/search` and the search
  UI omitted the page. Temporary stores and smoke listeners removed.
  #79 covers live restart, retry and citation verification.
- After correction: Rust forwards nullable page to Solid search. Repeat in
  Edge: upload completed in 3.55 s, persisted summaries matched, both APIs
  returned page 3, and `/search` showed **Page 3** beside the verbatim quote
  on the same card. PubMed keeps its section and no page. Rust and frontend
  checks above reran successfully; Python unchanged. Smoke stores removed.
