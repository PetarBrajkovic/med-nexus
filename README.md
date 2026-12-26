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

For an isolated Windows demo, follow the [disposable S1 setup](./docs/s1-smoke.md).
