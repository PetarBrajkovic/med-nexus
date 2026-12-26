# Batch 007 — Browser recovery and smoke isolation

This follow-up builds on the unmerged [Batch 006](006-s1-verification.md)
candidate `f8eedd57f723cf01c4ebd6b6bcfdb39238b75e53` (main base
`2a2a41cc25306576182b5252860cb493cb558582`). Includes #65 `e551f52` and
#66 `112e7ca` plus the prior #54 verification work. #54 remains open pending
interactive verification of the external article. No S2 work.

1. In `frontend/src/ImportPage.tsx`, the recovery control used to check status
   inside a Solid `Show` callback that already had a job. Polling changed its
   status without making the job absent. `interruptedJob()` now drives the
   condition itself. A synchronous guard rejects repeated clicks before the
   disabled state renders. See `ImportPage.test.tsx` for the polling transition,
   same-job completion, lost retry response and zero-total guidance.
2. `scripts/s1-smoke/run.py` restores Python on failed outage assertions.
   `qdrant_relay.py` holds a private loopback port and checks the server socket
   on every new connection before forwarding bytes. This costs a Windows TCP
   table lookup but protects against listener replacement during the smoke.
   `test_safety.py` exercises the replacement and failure paths.
3. Run the [root README block](../../README.md#disposable-s1-browser-check)
   on Windows. Watch job 3 go from running to interrupted to completed via
   **Retry** in production Edge. See [timings and safety checks](../s1-smoke.md).

## Verification

- 165 tests passed: 30 frontend, 59 Rust with disposable MySQL, 68 Python
  including real Qdrant, 8 smoke safety. Frontend typecheck/build, locked Rust
  build, fmt, all-target Clippy with warnings denied and pip check passed.
- Two live runs, including the exact README commands from a clean source
  export: 40 indexed, 40 skipped on repeat, gold PMID 21645374 first of eight,
  clean 502 and same-job browser retry (20 indexed in 3.38 s / 3.39 s).
  Disposable processes stopped and stores removed in both runs.
- Both exited 1 only because the canonical PubMed link returned a challenge
  instead of the article. Verify the visible PMID and title in a normal
  interactive browser. HTTP 200 alone does not satisfy that check.
