# 002 — Evidence search, PubMed and embeddings

Base `e4b933117c72ac27bd738603f8ae210f4737d116`. Included #39 `570922f`,
#43 `09618d7`, #45 `9c0f3b3`. No selected issue excluded.

## Read in order

1. `backend/src/routes.rs` separates API errors from SPA fallback. Follow
   `search.rs` into `db/documents.rs`: one metadata lookup, then walk Python's
   ranked chunks so repeats retain their positions. Log and drop missing rows.
   `backend/README.md` defines the browser response for #63.
2. `ai-service/app/main.py` owns the shared client and request logging.
   `pubmed.py` resolves queries or expands seed PMIDs, then parses EFetch XML
   on a separate request. Run one process: the 3/s (10/s keyed) limit is local.
   Set `NCBI_EMAIL` for external calls; never commit credentials.
3. `ai-service/app/chunking.py` uses untruncated tokenizer offsets to preserve
   original text. Word boundaries make the 400/50 windows approximate.
   `embeddings.py` loads BGE and BM25 once per process. FastEmbed's BM25
   indices and weights convert directly to lists for `SparseVector`. Configure
   `Modifier.IDF` on the Qdrant sparse field (#47); use BM25 `query_embed`
   for searches (#49). See `ai-service/MODELS.md` for the first download.

## Reproduce and verify

Follow the service READMEs with a disposable MySQL database, Python 3.14
venv and built frontend. Start Python with `python -m app`, point Rust's
`PYTHON_URL` at it and run `cargo run --locked` in `backend/`. Open `/search/deep`
on Rust to load the SPA. Try duplicate PMIDs without expansion at Python's
`/docs`. Run `cargo test --test http` for ranked results with wiremock.

- Rust fmt, all-target Clippy with warnings denied, 55 tests including MySQL,
  and SQLX_OFFLINE locked build passed. Python pip check and 58 tests passed
  with NCBI fixtures and real BGE/BM25 inference. Frontend clean install,
  six Vitest tests, type check and build passed.
- Local HTTP smoke on Rust 3102 and Python 8102: DB and AI healthy, SPA deep
  link and assets matched the build, API 404 stayed JSON. Blank search returned
  422; valid search mapped Python's absent `/search` to 422 `ai_rejected`.
  PubMed validation and local PMID deduplication passed. Without `NCBI_EMAIL`,
  fetch returned 503 and a Rust query import transitioned to interrupted.
- No live NCBI, Qdrant server or successful live retrieval verified. Indexing,
  retrieval and browser workflows remain for #47, #49, #53, #63 and #54.

## Review correction

#43 `9ee08a2` rejects nonempty ESearch error entries with 422 even if NCBI
also returns IDs. A saved invalid-field fixture reproduced the previous 200.
The Python suite and live local smoke above passed again after correction.
Revisit PMID validation before Rust job creation (one malformed ID can fail
its batch) and exclusion of stale vectors for pending or failed rows in #47/#49.
