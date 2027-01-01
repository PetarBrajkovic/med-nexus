# Rust ↔ Python API contract

The contract between the **Rust API service** and the **Python AI service**. Decided in
[Rust↔Python boundary and API contract](https://github.com/PetarBrajkovic/med-nexus/issues/12);
the reasoning is in [ADR 0002](./adr/0002-rust-orchestrates-python-stateless.md).

This file describes **what goes over the wire**: endpoints, purpose, and example JSON.
It deliberately contains no Rust or Python types or signatures; designing those is
part of the work. Once the Python side exists, FastAPI's auto-generated `/docs` page
is a check that it matches this file. If they disagree, fix one of them; don't let
them drift.

## Ground rules

- **Who talks to whom.** Browser → Rust only. Rust → Python only. Python is never
  called by the browser, so it needs no CORS and no auth.
- **Rust serves the frontend.** The compiled frontend in `frontend/dist/` is served by Rust
  on the same host and port as `/api`. Same origin means no CORS anywhere.
- **Python binds `127.0.0.1`.** No auth between services (single machine). If it were
  ever deployed on a network, a shared-secret header would be the next step.
- **Python is stateless.** It never touches MySQL and keeps no jobs or sessions.
  Its only persistent state is Qdrant (vectors + chunk text).
- **MySQL is Rust's alone.** Anything Python produces that must be kept (document
  metadata, summaries) comes back in a response, and Rust saves it.
- **Documents are identified by a UUID that Rust generates.** Rust saves the document
  row (`status = pending`) **before** asking Python to index it, so Qdrant never
  holds vectors that no MySQL row knows about.
- **JSON** everywhere except `/pdf/extract` (multipart). Field names are `snake_case`.
- **The evaluation harness is the one other caller.** `eval/` calls `/search` and
  `/answer` directly on `127.0.0.1`, using the optional evaluation-only fields below,
  which Rust never sends. To map result UUIDs to PMIDs it reads the `documents` table
  as a **read-only** MySQL user; it never writes. Decided in
  [Evaluation harness design](https://github.com/PetarBrajkovic/med-nexus/issues/17).

## Timeouts (set on Rust's HTTP client, per call)

| Call | Timeout | Why |
|---|---|---|
| `/answer` | ~180 s | one CPU LLM call, typically 30–60 s |
| `/summarize` | ~15 min | map-reduce over one long PDF, ~16 LLM calls |
| everything else | ~60 s | bounded work (one batch) |

## Errors

Python uses FastAPI's default error body with a meaningful HTTP status:

```json
{ "detail": "PDF contains no extractable text" }
```

- `422`: bad input (malformed request, unreadable PDF, unknown PMID)
- `409`: a document write overlaps an in-flight index batch or deletion
- `503`: a dependency is down (Ollama, Qdrant, PubMed)
- `500`: a bug

Rust **never forwards Python's error body to the browser**. It maps every failure
into its own error type and returns one browser-facing shape:

```json
{ "error": { "code": "ai_unavailable", "message": "The AI service is not responding." } }
```

| What happened on the Python call | Rust returns to the browser |
|---|---|
| timed out | `504` |
| connection refused | `502` |
| Python `409` on document deletion | `409` (`job_running`) |
| Python `4xx` on other calls | `422` |
| Other unexpected status on document deletion | `502` |
| Python `5xx` | `502` |

## Ingest flow (Rust drives it)

An **ingest job** is a row in MySQL. Rust runs it in a background task, makes short calls to
Python, and records progress in MySQL. The browser polls Rust for status.

**PubMed import:**

1. `/pubmed/resolve`: query or PMIDs → final PMID list
2. in batches of ≤ 200: `/pubmed/fetch` → Rust saves document rows (UUID, `pending`) →
   `/index` → Rust marks them `indexed` (or `failed`)

**PDF upload:**

1. Rust saves the file as `data/uploads/{uuid}.pdf` and the document row (`pending`)
2. `/pdf/extract` (sends the bytes) → text + pages/sections
3. `/index` → `indexed`
4. `/summarize` → Rust saves section and document summaries

**Failures:** if a call fails, the affected documents are marked `failed` with the error
message, and the job **continues** with the next batch. It ends as "completed with N
failures". There are no automatic retries; a manual "retry failed" re-runs only the
failed documents. This is safe because `/index` is idempotent.

---

## Endpoints

### `GET /health`

Liveness: HTTP `200` with `status: "ok"` even when dependency checks fail.
The three probes run concurrently with a one-second budget each, without
proxies or redirects:

- `qdrant`: Qdrant's `/healthz` returned HTTP `2xx`; this does not check the collection.
- `ollama`: Ollama's `/api/version` returned HTTP `2xx`.
- `ollama_model`: the selected tag, `medgemma2:e4b-q4_K_M`, even when unavailable.
- `ollama_model_ready`: `true` only if `ollama` is `true` and Ollama's
  `/api/tags` returns HTTP `2xx` with a valid `models` list containing an entry
  whose `name` is the exact selected tag. A non-`2xx` response, transport error,
  timeout, malformed catalog or missing tag makes readiness `false`.
  This checks installation, not whether the model is loaded or can generate.

Model readiness is independent of Qdrant and does not gate `/search`.

```json
{
  "status": "ok",
  "qdrant": true,
  "ollama": true,
  "ollama_model": "medgemma2:e4b-q4_K_M",
  "ollama_model_ready": true
}
```

### `POST /pubmed/resolve`

Turn a search query or a PMID list into the final PMID list to import, optionally
expanded with PubMed "similar articles" (this is how the evaluation distractors are
pulled in). Exactly one of `query` / `pmids` is given.

```json
{ "query": "metformin gestational diabetes", "max_results": 100 }
```
```json
{ "pmids": ["21645374", "18802093"], "similar_per_pmid": 10 }
```
Response (deduplicated, inputs first):
```json
{ "pmids": ["21645374", "18802093", "19156208", "..."] }
```

### `POST /pubmed/fetch`

Fetch and parse up to 200 PMIDs. PMIDs that PubMed doesn't return are listed in `missing`.

```json
{ "pmids": ["21645374", "18802093"] }
```
```json
{
  "documents": [
    {
      "pmid": "21645374",
      "title": "Do mitochondria play a role in remodelling lace plant leaves during programmed cell death?",
      "abstract": "Programmed cell death (PCD) is ...",
      "journal": "BMC Plant Biology",
      "year": 2011,
      "authors": ["Lord CE", "Wertman JN", "..."],
      "mesh_terms": ["Mitochondria", "Apoptosis", "..."]
    }
  ],
  "missing": []
}
```

### `POST /pdf/extract`

`multipart/form-data` with one field, `file` (the PDF bytes). Returns the text split
by page; `sections` is best-effort and may be empty.

```json
{
  "page_count": 12,
  "pages": [ { "page": 1, "text": "..." }, { "page": 2, "text": "..." } ],
  "sections": [ { "title": "Introduction", "start_page": 1, "text": "..." } ]
}
```

### `POST /index`

Chunk, embed (dense + sparse) and upsert into Qdrant a batch of documents that
already have a MySQL row. **Idempotent:** a document's existing points are replaced,
so indexing the same `document_id` twice never duplicates chunks. The single
Python process reserves every document ID in a batch until the whole batch
finishes, even if Rust times out or disconnects. A write overlapping one of
those IDs (or an active deletion) returns `409`.

Each chunk's Qdrant payload holds `document_id`, `chunk_index`, the **verbatim chunk
text** (what the evidence panel quotes), and `page`/`section` when known. Titles,
PMIDs and so on are **not** copied into the payload; Rust looks them up in MySQL.
The **title is part of the indexed text**, though: for PubMed imports Rust sends
title + abstract as the text, so titles are searchable.

```json
{
  "documents": [
    {
      "document_id": "6f1c2a9e-3b7d-4c55-9a51-2f0d8e7b1c44",
      "pages": [ { "page": null, "section": "Abstract", "text": "Do mitochondria play a role in remodelling lace plant leaves during programmed cell death?\n\nProgrammed cell death (PCD) is ..." } ]
    }
  ]
}
```
Response, one entry per document. A failure for one document doesn't fail the batch:
```json
{
  "results": [
    { "document_id": "6f1c2a9e-...", "status": "indexed", "chunk_count": 3 },
    { "document_id": "0b7e...",      "status": "failed",  "error": "empty text" }
  ]
}
```

### `POST /summarize`

Hierarchical (map-reduce) summary of one long document. **PDF uploads only**; whether
abstracts skip it is still open on the map. Long-running; see Timeouts.

```json
{
  "document_id": "6f1c2a9e-...",
  "sections": [ { "title": "Introduction", "text": "..." }, { "title": "Methods", "text": "..." } ]
}
```
```json
{
  "section_summaries": [ { "title": "Introduction", "summary": "..." } ],
  "document_summary": "..."
}
```

### `DELETE /documents/{document_id}`

Remove all of a document's points from Qdrant. Rust calls this before deleting the
MySQL row. Returns `204`, including when nothing was there. If the ID is
still reserved, returns `409` without removing any points. Rust retains the
MySQL row and PDF so the admin can retry deletion.

### `POST /search`

Hybrid retrieval (dense + sparse, fused), then rerank. No LLM. Used by `/answer`
internally and directly by the evaluation (Recall@k, MRR).

```json
{ "query": "Does metformin reduce macrosomia in gestational diabetes?", "top_k": 8 }
```
Evaluation-only optional fields (ablations), defaulting to the production setup:
```json
{ "query": "...", "top_k": 50, "retrieval": "dense", "rerank": false }
```
`retrieval` is `"dense"`, `"sparse"` or `"hybrid"` (default); `rerank` defaults to `true`.
The reranker's candidate pool is never smaller than `top_k`.
```json
{
  "chunks": [
    {
      "document_id": "6f1c2a9e-...",
      "chunk_index": 1,
      "text": "Neonatal macrosomia was less frequent in the metformin group ...",
      "page": null,
      "section": "Abstract",
      "score": 0.87
    }
  ]
}
```

### `POST /answer`

Search, check abstention, then one LLM call. Rust calls only this endpoint for users.
`use_retrieval: false` skips retrieval entirely; it exists for the no-RAG baseline in
the evaluation. `decision: true` (evaluation-only, default `false`) returns a
PubMedQA-style `"decision": "yes" | "no" | "maybe"` field (`null` when abstained).
With retrieval, the same generation must either explicitly report insufficient
evidence or supply a decision and cited answer. The evidence flag is internal
to model generation. Malformed responses remain service errors, not abstentions.

In an answer with retrieval, each key finding must cite at least one marker.
Inline markers and finding citations resolve through `citations`; each citation
identifies a chunk by `(document_id, chunk_index)`, not by array position. The
no-RAG baseline has no evidence chunks or citations; its findings may be uncited.

```json
{ "question": "What did the trial measure?", "top_k": 8, "use_retrieval": true }
```
Answer (synthetic example):
```json
{
  "abstained": false,
  "answer": "The trial measured sleep duration [1] and time to fall asleep [2].",
  "key_findings": [
    { "text": "Sleep duration was recorded daily.", "citations": [1] },
    { "text": "Time to fall asleep was recorded nightly.", "citations": [2] }
  ],
  "citations": [
    { "marker": 1, "document_id": "6f1c2a9e-4702-4a8f-a650-a61b84d36d5b", "chunk_index": 3 },
    { "marker": 2, "document_id": "6f1c2a9e-4702-4a8f-a650-a61b84d36d5b", "chunk_index": 7 }
  ],
  "chunks": [
    {
      "document_id": "6f1c2a9e-4702-4a8f-a650-a61b84d36d5b",
      "chunk_index": 7,
      "text": "Participants recorded how long it took them to fall asleep each night.",
      "page": 4,
      "section": "Methods",
      "score": 0.87
    },
    {
      "document_id": "6f1c2a9e-4702-4a8f-a650-a61b84d36d5b",
      "chunk_index": 3,
      "text": "Participants recorded their total sleep duration each day.",
      "page": 2,
      "section": "Methods",
      "score": 0.83
    }
  ]
}
```
Abstention (no chunks or best score below the threshold, so no LLM call is
made). Weak original chunks may be returned for transparency, as in this
example. A service failure is a non-`2xx` error, not an abstention.
```json
{
  "abstained": true,
  "reason": "insufficient_evidence",
  "answer": null,
  "key_findings": [],
  "citations": [],
  "chunks": [
    {
      "document_id": "0b7e1c42-91d3-4f58-8a29-0d6ef379c4b5",
      "chunk_index": 0,
      "text": "The trial enrolled 60 participants.",
      "page": null,
      "section": "Abstract",
      "score": -2.4
    }
  ]
}
```

Rust adds the title, PMID and link to each citation from MySQL, then builds the evidence
panel. The abstention threshold lives in Python; Rust only reads `abstained`.

---

## Settled elsewhere

- **No owner filter** on `/search` / `/answer`: uploads go into one shared knowledge base (Auth design, #14; ADR 0003).

## Still open (tracked on the map, not here)

- Exact chunk size and section-aware chunking
- Streaming answers (SSE) as a later UX improvement
