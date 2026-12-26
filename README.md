# MedNexus

A locally-run clinical knowledge assistant built on Retrieval-Augmented Generation (RAG).
It retrieves evidence from medical literature, cites it, and supports clinical judgment
without replacing it. **Not an AI doctor.**

See [the plan](./docs/PLAN.md) for scope and design and [the glossary](./docs/GLOSSARY.md) for terminology. Architecture decisions are in [docs/adr/](./docs/adr/).

## Layout

| Folder | What | Language |
|---|---|---|
| `backend/` | API service: auth, MySQL, uploads, history, audit, orchestration | Rust |
| `ai-service/` | AI service: ingest, chunking, embeddings, hybrid retrieval, reranking, LLM, evaluation | Python |
| `frontend/` | Thin demo UI, Solid 2.0 SPA built with Vite | TypeScript |
| `docs/` | Project plan, glossary, ADRs and research notes | — |

## Local infrastructure (native, no Docker)

- MySQL 8.4
- Qdrant (Windows binary)
- Ollama (Windows)

## Disposable S1 browser check

Use Windows Git Bash in a clean checkout. Do not create `backend/.env` or
point the runner at existing stores. It starts disposable MySQL and Qdrant,
Python and Rust on loopback and drives Edge through import, search, a Python
outage and a Rust restart. Leave ports 13306, 16633, 16634, 18106 and 13106 free.
See the [runbook](./docs/s1-smoke.md) for expected results and cleanup.

Prerequisites: CPython 3.14, Node 24, Rust/MSVC, MySQL 8.4 native binaries, Edge,
GitHub CLI, `unzip`, and internet access to GitHub, NCBI and (on cache miss)
Hugging Face. Ollama is not required. Smoke-only Python dependencies are Playwright
(Edge automation), PyMySQL (disposable database bootstrap and read-only probes),
pywin32 (Windows Job Objects) and psutil (TCP socket ownership). Configure a
monitored `NCBI_EMAIL` privately in Windows User scope; do not echo it, place it in `.env`,
or pass it on the command line. Launcher exit code 12 means the setting is
missing or blank. No NCBI key is needed; the runner does not use one.

From the repo root, run this as one block: a failed setup command exits the
subshell before the smoke can pick up stale build or download artifacts. Adjust
the MySQL binary path if needed.

```bash
(
  set -euo pipefail
  scratch=$(mktemp -d)
  printf 'Download and Rust build scratch: %s\n' "$scratch"
  rust_target=$(cygpath -am "$scratch/rust-target")
  (cd frontend && npm ci && npm test && npm run build)
  (cd backend && SQLX_OFFLINE=true cargo build --locked --target-dir "$rust_target")
  (cd ai-service && py -3.14 -m venv .venv)
  pyexe=ai-service/.venv/Scripts/python.exe
  "$pyexe" -m pip install --only-binary=:all: -r ai-service/requirements.txt \
    playwright==1.66.1 PyMySQL==1.2.4 pywin32==312 psutil==7.2.2
  "$pyexe" -m pip check

  gh release download v1.20.0 -R qdrant/qdrant \
    -p qdrant-x86_64-pc-windows-msvc.zip -D "$scratch"
  unzip -q "$scratch/qdrant-x86_64-pc-windows-msvc.zip" -d "$scratch"
  pqa_revision=1f00b98d5cc626844bf8c4ca513b6e62c40071ec
  gh api -H 'Accept: application/vnd.github.raw+json' \
    "repos/pubmedqa/pubmedqa/contents/data/ori_pqal.json?ref=$pqa_revision" \
    > "$scratch/pqa-l.json"
  qdrant=$(cygpath -am "$scratch/qdrant.exe")
  dataset=$(cygpath -am "$scratch/pqa-l.json")

  "$pyexe" -u scripts/s1-smoke/run.py --headed \
    --mysql-bin 'C:/Program Files/MySQL/MySQL Server 8.4/bin' \
    --qdrant "$qdrant" --backend "$rust_target/debug/backend.exe" \
    --dataset "$dataset"
)
```
