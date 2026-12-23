# Batch 003 — Qdrant indexing (#47)

Base `6b082f1bc11d03cbda9b1deae4d698cbcd1f801d`; implementation
`4e669d1c6a14bb476449bb2bcbd28ee2614e9af3`. Only #47 was eligible.
Retrieval (#49), browser import (#53), search (#63) and wiring (#54) remain separate.

## Read in order

1. `ai-service/app/main.py`: startup and writes ensure the configured collection.
   Health reports reachability, not schema compatibility. Offline startup is allowed.
2. `app/indexing.py`: Rust supplies existing document UUIDs. Each page is chunked
   separately; empty documents fail individually. Original text stays in Qdrant.
3. `app/qdrant.py`: dense cosine and sparse BM25/IDF vectors share one point.
   Stable document/chunk IDs let retries overwrite points before stale ones are
   removed. The two writes are not atomic: retry interrupted replacements.
   The lock is process-local; run a single service process.
4. `tests/test_index.py`: public HTTP behavior and stored vectors/payloads.

## Reproduce

From `ai-service/`, follow `README.md` for Python 3.14 venv, dependencies and
model cache. Start local Qdrant, set `QDRANT_TEST_URL` to its REST URL and run
`python -m pytest -q` in the venv. Live tests use disposable collections.
For a demo set `QDRANT_URL` and a dedicated `QDRANT_COLLECTION`, start
`python -m app`, and use `/docs` to submit the contract example twice with
shorter text the second time. Delete the UUID twice (204 both times).

Integration: `pip check` clean; 64 passed with Qdrant 1.20.0 on loopback port
16333, including all five marked tests (also passed separately). With an
unreachable loopback port, startup succeeded, health returned 200 with
`qdrant: false`, and index and delete returned 503. No Rust/browser end-to-end
run; this batch changes only the Python service.
