# Batch 013 · S3 plan 013 · PDF verification

Base `5f2fcf7671ab345ec8105d091296bb7ff57dc3fd`. #79 only, worker `0ecde5321119a0f19853f1489f1f15b2dcb28e2a`. No exclusions or application changes. Dispatch: one W3 worker and one independent review; no correction or recheck.

## Reproduce and trace

Follow the [Windows runbook](../../README.md#s3-browser-smoke-pdf-provenance-and-restart-recovery) with the listed ports free. In `scripts/s3-smoke/`, read `fixtures.py` for the original fictional survey, then `verify.py` starting at `checks`. The runner reuses S1/S2 disposable services. Watch Edge retry the interrupted upload, then follow the answer citation to the page 3 quote. Blank page 2 makes accidental renumbering visible. `test_verify.py` checks both fixtures and guards against duplicate points, altered quotes and mismatched citations.

## Integration evidence

The worker passed twice. On the integrated tree, 81 frontend tests, four smoke tests, Vite and locked offline Rust builds, `pip check` and `git diff --check` passed. No Rust or AI application source changed; their full unit suites were not rerun.

- Headed Edge: upload 202 in 0.10 s. Stopped owned Rust at 0.48 s after indexing; browser showed interruption at 3.49 s. Retry completed in 3.06 s with the same job and document, two unchanged Qdrant chunks and no duplicates. All three rendered summaries matched MySQL and survived another Rust restart.
- Search in 1.43 s showed the original page 3 quote. Answer in 1.28 s; inline [1] focused the matching page 3 evidence for chunk 1.
- Image-only input failed as non-retryable `pdf_unreadable` in 3.44 s with no new points or summary. PMID 21645374 indexed in 3.40 s without Ollama, two chunks and no summaries. Disposable Ollama was ready again in 2.05 s. Owned processes, stores, listeners and setup scratch removed.

This checks one post-index interruption window and simple text extraction, not arbitrary crash points, layout fidelity or model quality. A missed timing window fails the check. No product blocker observed. S4 auth follows approved S3 delivery.
