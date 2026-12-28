# MedNexus AI service

From `ai-service/` in Windows PowerShell (no activation needed):

```powershell
py -3.14 -m venv .venv
.\.venv\Scripts\python -m pip install --only-binary=:all: -r requirements.txt
.\.venv\Scripts\python -m pip check
.\.venv\Scripts\python -c "import fastapi, uvicorn, pydantic, httpx, fastembed, qdrant_client, pytest"
.\.venv\Scripts\python -m pytest -q
.\.venv\Scripts\python -m app
```

Verified on Windows AMD64 with CPython 3.14.7: wheel installation, all seven
imports (including FastEmbed with ONNX Runtime 1.32.0), `pip check`, pytest and
Uvicorn startup passed. No 3.13 fallback was needed. Only direct dependencies
are pinned. The import check does not download or run an embedding model.
`.venv/` is ignored by Git.

## Run and inspect

The launcher defaults to `127.0.0.1:8000`. Set `AI_HOST` to a numeric loopback
address only and `AI_PORT` to 1–65535 before starting. Use the launcher rather
than exposing the unauthenticated app through a public Uvicorn bind. Stop with
Ctrl+C. For example, to use the smoke-test port:

```powershell
$env:AI_PORT = '8040'
.\.venv\Scripts\python -m app
```

In a second terminal, open <http://127.0.0.1:8040/docs> or run:

```powershell
Invoke-RestMethod http://127.0.0.1:8040/health
```

`GET /health` returns HTTP 200 with
`status: ok` even when dependencies are offline. The `qdrant` and `ollama`
booleans report HTTP 2xx from `$QDRANT_URL/healthz` and
`http://127.0.0.1:11434/api/version` respectively. Checks run concurrently
with a one-second budget each, without proxies or redirects. They do not
check collection or model readiness.

For integration, set Rust's `PYTHON_URL` to the matching base URL (for example
`http://127.0.0.1:8040`) before starting the configured backend. Its
`GET /api/health` should report `ai: true` regardless of the dependency flags.
Python needs no database credentials.

`app/schemas.py` defines the S1 PubMed, indexing and search wire models only.
Tests read the [contract examples](../docs/api-contract.md) and expand shortened
UUIDs as in `backend/tests/python.rs`. PubMed and embedding implementations can
import these models independently. Health checks never load embedding models.

## PubMed import

Before launching, set `NCBI_EMAIL` to a monitored contact address and optionally
`NCBI_TOOL` (default `mednexus`) in the same PowerShell session. Follow the
[NCBI usage and registration guidelines](https://www.ncbi.nlm.nih.gov/books/NBK25497/).
For example, replace the placeholder address before use:

```powershell
$env:NCBI_EMAIL = 'your-contact@example.org'
$env:LOG_LEVEL = 'INFO'
.\.venv\Scripts\python -m app
```

The optional `NCBI_API_KEY` environment variable raises the shared limit from
3 to 10 E-utilities requests per second. Supply it privately; never put a key in
source control or a URL. Run one service process: the limiter is process-local,
not shared with other programs using the same IP or key. The client sends tool,
email, key (if set) and query or PMIDs as HTTPS form fields to NCBI. Use public
literature queries only. Without an email, calls requiring NCBI return 503;
health and local PMID deduplication still work.

- `POST /pubmed/resolve`: query search defaults to 100 results. PMID lists keep
  their first-seen order. Omit `similar_per_pmid` or set it to zero for local
  resolution; a positive limit adds related articles after the input PMIDs.
- `POST /pubmed/fetch`: send 1–200 PMIDs. Absent abstracts are `null`; omitted
  records are listed in `missing`. See `/docs` for request and response models.

Errors have a `detail` field: 422 for invalid input, 503 for unavailable PubMed
and 500 for unexpected errors. `LOG_LEVEL` defaults to `INFO` (method, path,
status; no request bodies or query strings). `WARNING` suppresses routine request
logs; unexpected errors log a traceback at `ERROR`. Restart after changing settings.
The PubMed tests use saved fixtures and mock HTTP transport, with no NCBI setup.

## Indexing and deletion

Run a local Qdrant server (tested with 1.20.0). These are the defaults;
override them before starting the service. Use a dedicated collection.

```powershell
$env:QDRANT_URL = 'http://127.0.0.1:6333'
$env:QDRANT_COLLECTION = 'mednexus'
.\.venv\Scripts\python -m app
```

Startup creates or reuses `dense` (384, cosine) and `sparse` (BM25 with IDF)
vectors and a `document_id` keyword index. An offline server does not prevent
startup. Writes retry collection setup and return 503 if Qdrant is unavailable
or the configured collection is incompatible. Choose another name rather than
deleting an incompatible collection.

Use `/docs` with the [index example](../docs/api-contract.md#post-index).
`POST /index` chunks each page separately, numbers chunks from zero across the
document and loads the [models](MODELS.md) on first use. Empty documents fail
individually. A retry overwrites matching point IDs and removes stale chunks.
These are separate writes, so retry after an interrupted replacement. Run one
service process. `DELETE /documents/{document_id}` returns 204 even on repeat.

Live tests are skipped unless `QDRANT_TEST_URL` is set. They create and remove
unique test collections, ignoring `QDRANT_COLLECTION`. To include them in the
full suite, point the tests at a local test server:

```powershell
$env:QDRANT_TEST_URL = 'http://127.0.0.1:16333'
.\.venv\Scripts\python -m pytest -q
```

Use `-m qdrant` for live tests only or `-m "not qdrant"` to exclude them.

## Search

After indexing, use `POST /search` in `/docs` with the
[contract example](../docs/api-contract.md#post-search). By default Qdrant
fuses dense and BM25 rankings with reciprocal rank fusion (RRF). The service
requests `max(20, top_k)` candidates per branch and after fusion, then scores
query/chunk pairs with `BAAI/bge-reranker-base` and returns up to `top_k` chunks.
The first nonempty reranked search loads the ONNX model once per process.
Allow about 1.1 GB for the additional Hugging Face download in the
[FastEmbed cache](MODELS.md). No extra packages are needed.

For ablations, `retrieval` also accepts `dense` or `sparse`. With `rerank: false`,
`score` is the Qdrant score (RRF for hybrid, cosine or BM25 for one branch).
Otherwise it is the raw cross-encoder score, which can be negative. These
scores are not probabilities or comparable across modes.

To warm the models and reproduce the rank and timing check on 21 short synthetic
chunks, set `QDRANT_TEST_URL` as above and run:

```powershell
.\.venv\Scripts\python -m pytest -qs tests/test_search.py -m qdrant
```

This times five alternating warm requests per mode (`top_k: 5`) through
FastAPI's in-process test client, including local Qdrant but excluding indexing,
model loading and Rust. Longer chunks can take substantially longer to rerank.

## Answers

`POST /answer` uses the same hybrid search with reranking. Set
`ANSWER_SCORE_CUTOFF` before startup to override the provisional default `0.0`
(on the raw reranker score scale, not a probability). Equality passes the
cutoff. Empty or below-cutoff results abstain and return the available chunks
without generating. Score calibration is deferred to S6.

The prompt tries up to seven whole original chunks in rank order. An oversized
chunk is skipped, never truncated. At least one supplied chunk must meet the
cutoff. The service loads the selected model's GGUF vocabulary and merge ranks
from the local Ollama `/api/show` with `verbose: true` and caches the tokenizer
in memory. No separate model download or extra generation is needed. Restart
the AI service after replacing the model. Unsupported metadata returns 503
when an answer needs generation; empty or weak results can still abstain.

Ollama 0.40.16 reports a plain template but uses the `gemma4-small` renderer
for this tag. The budget counts the rendered user/model turns and BOS together
with the instructions, question, and numbered chunks. Each candidate is
counted as a whole prompt against 3,584 input tokens (4,096 context minus 512
reserved output tokens). The Ollama client still rejects a completion if its
reported prompt count exceeds that limit. A question that does not fit even
without evidence returns 422.

The single local call returns answer text and finding references, not evidence
quotes. The worker validates markers against the chunks in that prompt, then
builds citation identities and quotes from retrieval. The answer and each
finding must contain a letter or digit after markers are removed. Invalid
output and Ollama errors return 503, not abstention. This checks reference
integrity, not whether every claim is entailed by its citation. Use the optional
`use_retrieval: false` and `decision: true` flags only for evaluation as described in the
[contract](../docs/api-contract.md#post-answer).

### Recorded isolated example (#70)

With Qdrant 1.20.0 on test ports 17633/17634 and the selected local Ollama model,
index one page (page 4, section `Methods`) with this synthetic text:

> Participants recorded their total sleep duration and the time it took them to fall asleep each night.

Ask `What sleep outcomes did the trial measure?` at `top_k: 8`. The live service
returned 200 in 2.76 s with two findings, both citing `[1]`, and this answer:

> The trial measured total sleep duration and the time it took participants to fall asleep each night [1].

Marker 1 resolved to `6f1c2a9e-4702-4a8f-a650-a61b84d36d5b`, chunk 0; its text
matched the indexed page verbatim (score 3.878). Before indexing, the same
question abstained with no chunks. After indexing, `Do redwoods release seeds
from cones?` abstained and retained the original chunk (score −10.193). A no-RAG
decision call for `Is the Earth a planet?` returned `yes` with no citations or
chunks. This is a wiring smoke check, not an accuracy or latency benchmark.

### Recorded prompt-budget check (#70 corrective pass)

On Ollama 0.40.16 (model digest prefix `a08adf230cf2`) with disposable Qdrant
and the AI service on ports 17633 and 17634, respectively, seed Qdrant with the
six whole excerpts from the [#18 benchmark](https://github.com/PetarBrajkovic/med-nexus/issues/18#issuecomment-8151315090)
plus the abstract for PMID 30990260. For this boundary check the excerpts were
inserted as whole chunks with the service's dense and sparse embeddings, then
retrieved and reranked live; the production indexer did not split them.

| Live question | Retrieved → supplied | All candidates | Packed / Ollama reported | Result |
| --- | ---: | ---: | ---: | --- |
| What were the primary outcomes in the cited heart failure trials of dapagliflozin and empagliflozin? Keep the answer to two sentences and list at most two findings. | 6 → 6 | 3,502 | 3,502 / 3,502 | 503: model grouped citation markers, which the validator rejects |
| In DELIVER (PMID 36027570), what was the hazard ratio for the primary composite outcome? | 7 → 5 | 4,243 | 3,205 / 3,205 | 200: cited PMID 36027570; returned all five supplied texts verbatim |

The counted token IDs matched Ollama's returned context prefix on both calls.
The same tokenizer also counted 3,410 tokens for the saved #18 prompt, matching
its recorded count. These are budget and wiring checks, not grounding scores.
