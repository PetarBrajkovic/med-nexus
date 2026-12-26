# Batch 006 — S1 browser verification (blocked)

#54 verification work `be5d621fa66db663db686ccdcc856e9716669185` on base
`2a2a41cc25306576182b5252860cb493cb558582`. No product changes. The new
frontend defect #65 is a separate assignment. S1 is not complete.

1. Follow [the Windows runbook](../s1-smoke.md) from a clean worktree. It
   supplements the service READMEs for disposable native store startup. Use
   the headed command to watch import, evidence, outage and recovery in Edge.
2. `scripts/s1-smoke/run.py` starts isolated stores and services, drives the
   Rust-served SPA and compares job state with MySQL and the API. The
   `start-ai.ps1` launcher reads the Windows User contact for test Python.
3. For recovery, compare the job heading and retry control in
   `frontend/src/ImportPage.tsx` during a running-to-interrupted poll. Direct
   API retry is diagnostic only. The smoke exits nonzero on missing UI steps.

## Integration rerun

Fresh Python environment and pip check, locked Rust build, 29 frontend tests,
typecheck and production build passed. See the runbook for worker suite scope.
No changes to service code; Rust integration tests were not run. Headed live
smoke exited 1. Test processes stopped and temporary stores were removed.

- Twenty PQA-L seeds plus one related article each: 40 indexed in 9.54 s;
  repeat skipped all 40 in 3.43 s. First reranked search with cached weights
  took 5.70 s (60 s deadline), gold PMID 21645374 first of eight.
- The correct PubMed URL returned HTTP 200 but a challenge instead of article
  content. Verify the PMID and title via the evidence link in normal Edge.
- Python outage: clean 502 in 2.06 s; Rust and MySQL stayed healthy.
- Restart with 20 pending: browser showed interrupted after 3.19 s but no
  Retry. API retry finished all 20 in 2.23 s. Fix #65 and rerun the smoke
  before claiming browser recovery or closing #54.
