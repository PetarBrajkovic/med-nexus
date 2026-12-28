# MedNexus

Search medical literature locally. Import PubMed abstracts, ask a question and
read the original passages alongside their sources. MedNexus supports clinical
judgment; it does not diagnose.

## Run locally on Windows

1. Start MySQL 8.4 and Qdrant. [Configure the Rust API](backend/README.md).
2. [Start the Python search service](ai-service/README.md). Ollama isn't needed for search.
3. [Build the Solid frontend and start Rust](frontend/README.md), then open <http://127.0.0.1:3000>.

[Run the browser test with disposable data](docs/s1-smoke.md#run-on-windows)

## S2 browser smoke: cited answers and Ollama recovery

Run [#72](https://github.com/PetarBrajkovic/med-nexus/issues/72) in Windows Git
Bash from a clean checkout. Use the [S1 prerequisites](docs/s1-smoke.md#run-on-windows),
including a privately configured Windows User `NCBI_EMAIL`, plus native Ollama
and an existing model cache containing `medgemma2:e4b-q4_K_M`. No PQA-L download
is needed. Leave ports `13306`, `16633`, `16634`, `18106`, `13106` and `21434`
free. **Do not stop your usual Ollama on `11434`** or point the runner at existing
MySQL or Qdrant stores.

```bash
(
  set -euo pipefail
  scratch=$(mktemp -d)
  printf 'S2 setup scratch: %s\n' "$scratch"
  rust_target=$(cygpath -am "$scratch/rust-target")
  (cd frontend && npm ci && npm test && npm run build)
  (cd backend && SQLX_OFFLINE=true cargo build --locked --target-dir "$rust_target")
  py -3.14 -m venv "$scratch/venv"
  pyexe="$scratch/venv/Scripts/python.exe"
  "$pyexe" -m pip install --only-binary=:all: -r ai-service/requirements.txt \
    playwright==1.66.1 PyMySQL==1.2.4 pywin32==312 psutil==7.2.2
  "$pyexe" -m pip check

  gh release download v1.20.0 -R qdrant/qdrant \
    -p qdrant-x86_64-pc-windows-msvc.zip -D "$scratch"
  unzip -q "$scratch/qdrant-x86_64-pc-windows-msvc.zip" -d "$scratch"
  "$pyexe" -u scripts/s2-smoke/test_run.py -v
  "$pyexe" -u scripts/s2-smoke/verify.py --headed \
    --mysql-bin 'C:/Program Files/MySQL/MySQL Server 8.4/bin' \
    --qdrant "$(cygpath -am "$scratch/qdrant.exe")" \
    --backend "$rust_target/debug/backend.exe" \
    --ollama "$(cygpath -am "$LOCALAPPDATA/Programs/Ollama/ollama.exe")" \
    --model-cache "$(cygpath -am "$HOME/.ollama/models")"
)
```

Adjust executable and cache paths for non-default installations. Allow a few GB
for the temporary model copy. The runner copies only the selected tag and its
blobs; it does not pull models or write to the original Ollama cache. It reuses
S1's loopback stores, Qdrant ownership relay, and Windows Job Object cleanup.
Python's Ollama address is fixed in production, so the S2 launcher sets only that
address before importing the real app. No browser intercept, stub or fixture
supplies any live answer. Use the runner's sanitized output; do not enable raw
traces or print the NCBI setting.

**What to watch in Edge:**

1. **PubMed import** → **PMID list**, `10808977 21645374`, zero similar articles.
   Both must be indexed. Open **Ask a question** and submit “Can tailored
   interventions increase mammography use among HMO women?”
2. Under **Original evidence**, each quote must match the stored Qdrant payload
   exactly by `(document_id, chunk_index)`. Click the inline and finding markers:
   focus must land on the matching evidence heading. Follow the displayed
   `PMID 10808977` link; the browser must render the PubMed article title and
   PMID, not just reach the URL. The runner checks MySQL title and PMID separately.
3. Ask “What was the effect of hearing aids on tinnitus severity?” Expect
   **Insufficient evidence** with non-empty retrieved evidence below the
   provisional cutoff, no answer and no citations.
4. The runner stops only disposable Ollama and reserves its port without
   listening. The supported question should now show a clean `502 ai_failure`,
   not an abstention, while **Evidence search** in a second tab still finds
   `10808977`. It restarts Ollama on the same port and resubmits the retained
   question. The cited answer must return before the runner tears down its stack.

Ollama uses a 4,096-token context (3,584 input, 512 reserved output) and the
cutoff is `0.0` on the raw reranker score scale. The runner logs the exact model
tag, installed digest prefix, server version and browser request timings. This
is a wiring check, not a latency benchmark or an accuracy claim; calibration
and claim-support evaluation belong to S6.

Exit zero requires all checks, including source rendering and recovery. If
PubMed serves a challenge, report the navigation and the missing article as an
external failure; do not bypass the challenge. An interactive source check can
be recorded separately. Owned services and stores are cleaned up on failure too;
follow the [S1 cleanup guidance](docs/s1-smoke.md#isolation-and-cleanup) if a
path is retained. Delete the printed build/setup scratch separately when done.

### Recorded live run for #72

Headed Edge 159.0.4402.78; Ollama 0.40.16, digest `9f2540124fb2`.
Timings are from browser submit to HTTP response, except where noted.

| Check | Result |
| --- | --- |
| Import | Both abstracts indexed, four stored chunks, 3.51 s through job completion |
| Supported answer | `200` in 9.56 s; four exact quotes and six marker targets verified; `[1]` cited chunk 0 of PMID `10808977` |
| PubMed source | Canonical URL and HTTP `200` in 0.34 s; Edge showed a challenge, not the expected article after 15.35 s. Source rendering remains unverified. |
| Weak evidence | `200` abstention in 1.05 s; four retained chunks, best raw score `-10.195` |
| Ollama stopped | `502 ai_failure` in 3.09 s; no stale evidence; search returned `200` in 1.08 s and showed the expected PMID |
| Restored | Ollama ready in 2.10 s; retry returned `200` in 7.78 s with all quotes and marker targets verified again |

The run exited `1` for source rendering only. All disposable processes and
stores were removed; the normal Ollama listener was untouched.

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
