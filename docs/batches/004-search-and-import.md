# Batch 004 — Hybrid retrieval and browser import

Base `a3a2a2dedb65f6b976ca8a166e35e74ac54e2ef2`. #49 `9437bff`,
#53 `9584d21` (one corrective dispatch after a stalled process), #64 `114aec9`.
No selected issue excluded. #63 browser search and #54 end-to-end remain.

## Reading order and choices

- `frontend/src/ImportPage.tsx` and `imports.ts`: submit query or PMID list,
  then poll the job every three seconds without overlapping reads. Check status
  after lost responses; retry interrupted jobs with resolved work. Navigation
  cancels reads and timers; jobs continue on the server.
- `backend/src/imports.rs`: Rust rejected `similar_per_pmid` with 422 before
  #64. Positive expansion resolves seed batches of at most 200 via Python,
  deduplicates in memory before calculating totals and skips indexed articles.
  Large expansions cost memory. A failure before resolution requires a new job.
- `ai-service/app/search.py` and `qdrant.py`: dense and BM25 query embeddings,
  Qdrant reciprocal rank fusion, then a lazy BGE cross-encoder on at least
  `max(20, top_k)` candidates when available. Raw reranking scores can be
  negative and are not comparable with fusion scores. See `tests/test_search.py`.

## Reproduce and verify

Follow the service READMEs. Use separate MySQL and Qdrant test stores. Set
`QDRANT_URL`, `QDRANT_COLLECTION` and a monitored `NCBI_EMAIL` before starting
Python (`python -m app`). Build the frontend with `npm ci` and `npm run build`.
Point Rust at Python with `PYTHON_URL`, configure `DATABASE_URL` and `BIND_ADDR`,
then `cargo run --locked` from `backend/`. Open `/import` on Rust, choose PMID
list and request one related article. Use Python `/docs` for `/search`.

- Python 3.14: pip check clean, `python -m pytest -qs` with `QDRANT_TEST_URL`
  on port 16433: 68 passed (Qdrant 1.20.0, real FastEmbed and BGE). Warm
  five-request medians per mode, 21 short synthetic chunks, 20 candidates,
  top five: 10.35 ms hybrid vs 222.53 ms reranked. Naloxone moved from eighth
  to first. In-process FastAPI timings exclude load, Rust and the ~1.1 GB
  download; not a full-length passage benchmark.
- Rust fmt, all-target Clippy with warnings denied, locked build and 59 tests
  passed (real MySQL, wiremock Python). Frontend 18 tests, typecheck and build passed.
- Edge on Rust 13104, Python 18104, MySQL 8.4.11 and Qdrant: empty search
  succeeded. All three browser imports returned 202 and polled to real terminal
  states. Without `NCBI_EMAIL`, query and expansion interrupted at resolution;
  direct PMID completed with one failed fetch. No successful external PubMed
  fetch or live restart/retry verified. Those remain for #54.
