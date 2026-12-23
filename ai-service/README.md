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

`GET /health` is the only application route. It returns HTTP 200 with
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
