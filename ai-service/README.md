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
booleans report HTTP 2xx from `http://127.0.0.1:6333/healthz` and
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
import these models independently; neither is loaded by health checks.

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
