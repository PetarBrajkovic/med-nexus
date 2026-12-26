# S1 native browser smoke test (#54)

**Checkpoint incomplete.** At product base `2a2a41cc25306576182b5252860cb493cb558582`,
the live browser ran the expanded PubMed import, all-skipped repeat, cold gold
retrieval, Python outage and Rust restart. PubMed did not render the linked
article in the browser, and the interrupted job did not offer **Retry** ([#65](https://github.com/PetarBrajkovic/med-nexus/issues/65)).
A direct call to Rust confirmed backend recovery; it did not pass browser retry.

## Run on Windows

Use a clean worktree and Windows Git Bash. The root README links this runbook,
which is the disposable setup entry point. The [Python](../ai-service/README.md),
[Rust](../backend/README.md) and [frontend](../frontend/README.md) READMEs alone
still do not cover isolated native startup. If “only the READMEs” means the
README bodies without linked instructions, that criterion is not met; the
README-linked procedure below needs no out-of-band setup notes. Do **not** use the
backend README's normal database or create `backend/.env` for this smoke.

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

The runner checks the pinned PQA-L digest before starting any service. It refuses
to use busy ports `13306` (MySQL), `16633`/`16634` (Qdrant HTTP/gRPC), `18106`
(Python) and `13106` (Rust). Every service binds to loopback. Preflight is not a
port reservation: the runner checks listener PIDs against each service's Windows
Job Object before probing readiness or passing endpoints to a consumer. MySQL
bootstrap checks `@@datadir` again on the very connection that will change accounts
and create the schema. Qdrant runs in the disposable directory with a fresh
collection. Python receives only the URL of an exclusive, ephemeral loopback
relay, not the native Qdrant port. On each new upstream TCP connection the
relay checks the exact server-side socket against the original Qdrant executable
in its Windows Job Object before forwarding any bytes. Missing or mismatched
ownership closes the connection; even a replacement that accepts the handshake
receives no HTTP request. The same relay stays bound across Python restarts.
Rust runs outside the worktree so it cannot pick up a project `.env`.
The PowerShell launcher reads the User setting into the Python launch environment
only; service output is discarded. Do not enable raw request traces or paste
unsanitized logs. No fixtures, route intercepts, scripted upstream responses or
user stores are used by the acceptance run. The public model cache may be reused.

Exit zero means full automated acceptance passed. The runner closes its Edge
session, stops relay forwarding and drains each service's Windows Job Object,
even when its launcher has already exited. It releases the relay port and removes
disposable stores only after confirming all jobs are empty. Cleanup failures are
reported separately from any original failure.
If termination cannot be confirmed, the runner reports the retained directory;
verify its processes are gone before removing it. Kill-on-close is a fallback
for abrupt runner exit, not a guarantee that stores were removed. Do not free
ports by killing unknown listeners. If Windows holds a port in `TIME_WAIT`,
wait before rerunning. The download/build scratch path printed by the setup
block is separate; remove it after the demo if desired.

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
  the next test even if an outage assertion fails. The outage still fails the
  smoke; recovery is checked separately if Python comes back.
- The recovery check imports 20 unused PQA-L PMIDs without expansion. While
  Edge shows the running job, a read-only query of the disposable database waits
  until all 20 rows are linked and at least one is pending. The runner then kills
  only test Rust, restarts it against the same disposable stores and leaves the
  import page open. `interrupted` must be visible. The runner waits up to 150 seconds for the
  interrupted heading, clicking **Check status** if a failed poll exposes it
  during that wait. Clicking **Retry** must complete that same job. If no
  button appears, the runner calls the Rust retry endpoint and polls it only as
  a diagnostic, then fails the browser check. No direct API call can turn that
  failure into a pass.

## Recorded evidence

Windows native MySQL 8.4.11, Qdrant 1.20.0, CPython 3.14, Rust 1.100.0,
Node 24.19.0 and headed Edge 159.0.4402.78. Official PQA-L: 1,000 records;
file SHA-256 `8b3276be8942ebbd77f3ddcda12c1749bf0e490045a736fd8438ee40cf37a41d`.
Timings below are from the corrected runbook block (exit 1); job times include the page's three-second
poll cadence. No model downloads were included. Cold means the first reranked
search in that Python process: indexing had loaded the embedding models, but not
prewarmed the reranker. Rust's search deadline is 60 s.

| Check | Live evidence | Outcome |
| --- | --- | --- |
| Clean native startup | MySQL init 1.80 s; readiness MySQL 0.46 s, Qdrant 0.17 s, Python 2.70 s, Rust 1.19 s; Rust served production SPA | Pass (runner supplements READMEs) |
| Expanded import | Job 1, browser POST `202`; `completed` in 9.53 s; 40 indexed, 0 failed, 0 skipped. MySQL verified all 20 seeds plus 20 related PMIDs | Pass |
| Repeat same request | Job 2, browser POST `202`; `completed` in 3.41 s; 40 skipped, 0 indexed, 0 failed | Pass |
| Cold gold search | Browser `200` in 3.77 s and gold `21645374` visible at rank 1 of 8 | Pass for retrieval |
| Working link | Canonical href and browser navigation correct; headed Edge got `200` with challenge markers, no article ID or title rendered in 15 s | Not verified (external) |
| Stop test Python | Browser `502 ai_unavailable` in 2.08 s; clean error/no evidence; Rust health `db: true, ai: false` | Pass |
| Restart test Rust mid-import | Job 3 `running` at kill (0.80 s; 20 linked, 20 pending); same browser job `interrupted` 3.05 s after submit | Pass for interruption |
| Retry after restart | No **Retry** button. Diagnostic Rust POST `/api/imports/3/retry` returned `202`; same job `completed` in 1.62 s with 20 indexed, 0 failed | Browser blocked; backend confirmed |
| Cleanup | All owned process jobs drained; temporary stores removed; no smoke ports listening after acceptance failure | Pass |

### Runner safety checks

After setup, with the acceptance runner stopped, run:

```bash
ai-service/.venv/Scripts/python.exe -u scripts/s1-smoke/test_safety.py -v
```

All eight checks passed with an isolated CPython 3.14 venv. They use temporary
stores, ephemeral listeners and a separate Edge session, without PubMed calls.
Set `S1_TEST_MYSQL_BIN` if MySQL is installed elsewhere.

- A foreign listener was rejected without probing it and was still reachable
  after stopping the owned test job. A wrong `@@datadir` against a real disposable
  MySQL rejected bootstrap; blank-root login still worked and neither schema nor
  user existed.
- The relay forwarded data to an owned loopback server and rejected a competing
  bind to the relay port. A replacement on the native upstream port accepted
  TCP connections but received zero bytes, both while the original process was
  still alive without its listener and after it exited.
- An injected wrong outage response still restarted Python and ran the recovery
  check without turning the outage into a pass. When restart also failed, the
  original assertion survived and the restart error was reported separately.
- A descendant listened after its launcher exited. An injected termination
  failure preserved both the original failure and the directory while the child
  was live. Real termination then drained the job and cleared the listener.
- The runner rejected altered PQA-L bytes even with the expected first key and
  record count. Separately, injecting a failing `npm ci` into the runbook block
  exited with that failure and never reached Cargo, GitHub or the runner.
- The status wait timed out when neither signal appeared and resumed when a
  delayed **Check status** button appeared. In a separate live diagnostic with a
  four-second delay before restarting Rust, Edge resumed the failed poll for the
  same job and showed `interrupted` in 7.04 s. Browser retry was still blocked by
  #65; the diagnostic API retry was not an acceptance pass.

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
  `cargo fmt --check`, and Python `pip check` passed. The correction did not rerun
  Python or Rust integration suites; the earlier Python suite passed 62 checks
  with 6 Qdrant-marked checks skipped. This browser smoke used real Qdrant.
  Ollama, cold model downloads, broader retrieval quality and stale evidence
  during an outage without reloading were not tested.
- The parent owns the issue report, branch integration and any GitHub writes.
