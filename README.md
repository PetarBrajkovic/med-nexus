# MedNexus

Search medical literature locally. Import PubMed abstracts, ask a question and
read the original passages alongside their sources. MedNexus supports clinical
judgment; it does not diagnose.

## Run locally on Windows

1. Start MySQL 8.4 and Qdrant. [Configure the Rust API](backend/README.md).
2. [Start the Python search service](ai-service/README.md). Ollama isn't needed for search.
3. [Build the Solid frontend and start Rust](frontend/README.md), then open <http://127.0.0.1:3000>.

[Run the browser test with disposable data](docs/s1-smoke.md#run-on-windows)

## Roadmap

| Checkpoint | Status |
| --- | --- |
| [S1 · PubMed import and search](https://github.com/PetarBrajkovic/med-nexus/milestone/1) | Complete |
| [S2 · Answers with citations](https://github.com/PetarBrajkovic/med-nexus/milestone/2) | Next |
| [S3 · PDF uploads and summaries](https://github.com/PetarBrajkovic/med-nexus/milestone/3) | Planned |
| [S4 · Accounts and permissions](https://github.com/PetarBrajkovic/med-nexus/milestone/4) | Planned |
| [S5 · Search history and audit log](https://github.com/PetarBrajkovic/med-nexus/milestone/5) | Planned |
| [S6 · Evaluation](https://github.com/PetarBrajkovic/med-nexus/milestone/6) | Planned |
| [Final verification](https://github.com/PetarBrajkovic/med-nexus/issues/103) | Planned |

[Batch plan](https://github.com/PetarBrajkovic/med-nexus/issues/7) · [Project plan](docs/PLAN.md) · [Architecture decisions](docs/adr/)
