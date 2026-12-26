# S1 native browser smoke test (#54)

**Checkpoint incomplete.** At product base `2a2a41cc25306576182b5252860cb493cb558582`,
the live browser ran the expanded PubMed import, all-skipped repeat, cold gold
retrieval, Python outage and Rust restart. PubMed did not render the linked
article in the browser, and the interrupted job did not offer **Retry**.
A direct call to Rust confirmed backend recovery; it did not pass browser retry.

## Run on Windows

Use a clean worktree and Windows Git Bash. Follow the
[Python](../ai-service/README.md), [Rust](../backend/README.md) and
[frontend](../frontend/README.md) setup/build instructions. The READMEs describe
individual services, but do not by themselves explain how to boot fresh isolated
native stores. For this smoke, do **not** use the backend README's normal database
or create `backend/.env`: the runner supplies the equivalent disposable settings.
Prerequisites: CPython 3.14, Node 24, Rust/MSVC, MySQL 8.4 native binaries, Edge,
GitHub CLI and internet access to GitHub, NCBI and (on cache miss) Hugging Face.
Ollama is not required for S1 evidence search. Configure a monitored `NCBI_EMAIL`
privately in Windows User scope; do not echo it, place it in `.env`, or pass it on
the command line. Launcher exit code 12 means the setting is missing or blank.
No NCBI key is needed; the runner does not use one.

From the repo root:

```bash
(cd frontend && npm ci && npm test && npm run build)
(cd backend && SQLX_OFFLINE=true cargo build --locked)
(cd ai-service && py -3.14 -m venv .venv)
pyexe=ai-service/.venv/Scripts/python.exe
"$pyexe" -m pip install --only-binary=:all: -r ai-service/requirements.txt
"$pyexe" -m pip install playwright==1.66.1 PyMySQL==1.2.4
"$pyexe" -m pip check
```

```bash
scratch=$(mktemp -d)
gh release download v1.20.0 -R qdrant/qdrant \
  -p qdrant-x86_64-pc-windows-msvc.zip -D "$scratch"
unzip -q "$scratch/qdrant-x86_64-pc-windows-msvc.zip" -d "$scratch"
gh api -H 'Accept: application/vnd.github.raw+json' \
  repos/pubmedqa/pubmedqa/contents/data/ori_pqal.json > "$scratch/pqa-l.json"
sha256sum "$scratch/pqa-l.json"
```

```bash
"$pyexe" -u scripts/s1-smoke/run.py --headed \
  --mysql-bin 'C:/Program Files/MySQL/MySQL Server 8.4/bin' \
  --qdrant "$(cygpath -am "$scratch/qdrant.exe")" \
  --backend backend/target/debug/backend.exe \
  --dataset "$(cygpath -am "$scratch/pqa-l.json")"
```

The runner refuses to start unless ports `13306` (MySQL), `16633`/`16634`
(Qdrant HTTP/gRPC), `18106` (Python) and `13106` (Rust) are available. It binds
all services to loopback, creates a fresh MySQL data directory and schema/user,
and runs Qdrant in a new temporary directory with a fresh collection. Rust runs
outside the worktree so it cannot pick up a project `.env`. The PowerShell
launcher reads the User setting into the Python launch environment only; child
output is discarded. Do not enable raw request traces or paste unsanitized logs.
There are no fixtures, route intercepts, scripted upstream responses or existing
user stores in this check. The public model cache may be reused.

Exit zero means the full automated acceptance passed. On normal exit or failure,
the runner stops just the processes it started, closes its Edge session and
removes its temporary stores. If abruptly terminated, verify ownership before
stopping any leftovers, and remove only that run's disposable directory. Do not
free ports by killing unknown listeners. If Windows holds a port in `TIME_WAIT`,
wait before rerunning. The external download scratch directory is separate; remove
it after the demo if desired.

## Demo / expected behavior

- Watch Edge at Rust's `/import`. **PMID list**, the first 20 keys of official
  PubMedQA PQA-L in file order, **Similar articles per PMID = 1**. The first job
  should index the seeds plus related PMIDs; submitting exactly the same request
  again should show all skipped and zero failures. Related-article results can
  change upstream. No seed list or abstract is stored in the repo.
- Watch `/search` after a direct navigation and refresh. The question is “Do
  mitochondria play a role in remodelling lace plant leaves during programmed
  cell death?” (gold `21645374`, selected before retrieval). The gold document
  should be in the top eight passages. Click the gold PMID and verify the
  rendered PubMed article's PMID and title; a canonical href or HTTP 200 alone
  is not sufficient. If automated Edge receives a challenge, try the canonical
  link in normal interactive Edge and record what actually renders, without
  bypassing the challenge.
- When test Python stops, the same search should show a clean `502` with no
  evidence while Rust and MySQL stay reachable. The smoke restarts Python for
  the next test.
- The recovery check imports 20 unused PQA-L PMIDs without expansion. While
  Edge shows the running job, a read-only query of the disposable database waits
  until all 20 rows are linked and at least one is pending. The runner then kills
  only test Rust, restarts it against the same disposable stores and leaves the
  import page open. `interrupted` must be visible; **Check status** can resume a
  poll if one was lost. Clicking **Retry** must complete that same job. If no
  button appears, the runner calls the Rust retry endpoint and polls it only as
  a diagnostic, then fails the browser check. No direct API call can turn that
  failure into a pass.

## Recorded evidence

Windows native MySQL 8.4.11, Qdrant 1.20.0, CPython 3.14, Rust 1.100.0,
Node 24.19.0 and headed Edge 159.0.4402.78. Official PQA-L: 1,000 records;
file SHA-256 `8b3276be8942ebbd77f3ddcda12c1749bf0e490045a736fd8438ee40cf37a41d`.
Timings below are from the headed runner; job times include the page's three-second
poll cadence. No model downloads were included. Cold means the first reranked
search in that Python process: indexing had loaded the embedding models, but not
prewarmed the reranker. Rust's search deadline is 60 s.

| Check | Live evidence | Outcome |
| --- | --- | --- |
| Clean native startup | MySQL init 1.77 s; readiness MySQL 1.18 s, Qdrant 0.50 s, Python 2.55 s, Rust 1.53 s; Rust served production SPA | Pass (runner supplements READMEs) |
| Expanded import | Job 1, browser POST `202`; `completed` in 9.52 s; 40 indexed, 0 failed, 0 skipped. MySQL verified all 20 seeds plus 20 related PMIDs | Pass |
| Repeat same request | Job 2, browser POST `202`; `completed` in 3.42 s; 40 skipped, 0 indexed, 0 failed | Pass |
| Cold gold search | Browser `200` in 5.75 s and gold `21645374` visible at rank 1 of 8 | Pass for retrieval |
| Working link | Canonical href and browser navigation correct; headed Edge got `200` with challenge markers, no article ID or title rendered in 15 s | Not verified (external) |
| Stop test Python | Browser `502 ai_unavailable` in 2.09 s; clean error/no evidence; Rust health `db: true, ai: false` | Pass |
| Restart test Rust mid-import | Job 3 `running` at kill (0.80 s; 20 linked, 20 pending); same browser job `interrupted` 3.35 s after submit | Pass for interruption |
| Retry after restart | No **Retry** button. Diagnostic Rust POST `/api/imports/3/retry` returned `202`; same job `completed` in 2.23 s with 20 indexed, 0 failed | Browser blocked; backend confirmed |
| Cleanup | Owned processes stopped, ports no longer listening, temporary stores removed | Pass |

### Product defect (report separately)

The production import page updates its heading from `Job 3: running` to
`Job 3: interrupted` and shows `Total 20`, but renders neither **Retry** nor the
zero-total warning. **Check status** was also absent after the successful status
poll. Reproduced in repeated clean runs. The same job accepts and completes an
API retry, so this is not an unresolved expansion or a backend retry rejection.
The restart transition in `frontend/src/ImportPage.tsx` is the place to
investigate. The existing component retry test starts with an already-interrupted
response; it does not assert that **Retry** appears after `running → interrupted`.
No product code was changed.

### Limitations and remaining checks

- Reverify the public link from a browser/network that renders the article; the
  external response is not evidence of a broken MedNexus href. E-utilities
  import success does not prove browser access to the public article page.
- After a frontend fix, rerun with the production bundle and demonstrate the
  same restarted job finishing through **Retry** in Edge. The restart check
  covers jobs with linked rows, not a crash before rows are persisted, or an
  unresolved expansion (`total = 0`). Killing a real worker is timing-sensitive;
  missing the pending window is a failed smoke, not evidence of bad recovery.
- `npm test`: 29 passed; frontend typecheck/build, locked Rust build and
  `cargo fmt --check`, and Python `pip check` passed. Python `pytest -q`: 62 passed,
  6 Qdrant-marked checks skipped (no separate `QDRANT_TEST_URL` configured for
  pytest); the browser smoke used real Qdrant. Rust integration suite, Ollama,
  model-download cold latency and broader retrieval quality were not measured.
- The parent owns the issue report, branch integration and any GitHub writes.
