# Batch 020 — private history and audit retention

Planned row 020, [#93](https://github.com/PetarBrajkovic/med-nexus/issues/93).
Base `369dcec`, worker `208bd1b`, integration `9a06507`. No exclusions or
application changes. Correction `6cf60f4` followed the initial review.
One worker, one correction, one review and one focused recheck (4/4 calls).

## Reproduce and inspect

Run the [S5 block](../../README.md#s5-browser-smoke-private-history-and-audit-retention)
in Windows Git Bash with Edge, private NCBI configuration, cached MedGemma and
the six smoke ports free. Watch the admin import PMID 10808977 and the reader
upload the fictional PDF. After both ask questions, delete the PDF as admin,
reopen the reader’s saved Page 3 citation, then delete both history entries
and inspect Audit log.

Start at `main` and `checks` in `scripts/s5-smoke/verify.py`. Separate Edge
contexts let direct requests use each browser’s cookies. Comparing snapshots
against original responses and audit records against MySQL distinguishes
server enforcement from hidden controls. `test_verify.py` checks that altered
snapshots, unexpected fields, mismatched events and lost records fail the run.

## Verification

- Integration passed `pip check`, `python scripts/s5-smoke/test_verify.py -v`
  (5), `npm ci`, `npm test` (129), `npm run build`, offline SQLx
  `cargo build --locked` and `git diff --check`. Worker also passed 9 Rust
  tests with `cargo test --locked --test history --test audit`.
- Headed Edge passed in 31.30 s for the worker and 32.35 s on integration.
  Integration indexed PubMed in 3.43 s and the PDF in 6.55 s. Both answers
  had working citations. Foreign reads and deletes returned 404 both ways.
  The exact saved quote survived removal from MySQL, disk and Qdrant.
- Both owner deletes returned 204. The failed login and two question events
  survived unchanged. The admin UI and API exposed only allowed fields;
  anonymous and reader requests returned 401 and 403 respectively. Test
  services stopped, temporary stores were removed and all smoke ports closed.

No product defect reproduced. The README covers recovery and the verifier’s
session and UTC fixes. Live PubMed and cited model output are required. This
checks immediate retention, not long-term expiry, pagination or concurrency.
Evaluation follows S5 approval.

## Focused correction

Review found that matching database values alone could miss an email in an
otherwise permitted audit field. Checking denial codes alone could miss extra
records in an error response. The verifier now compares events with the actual
smoke actions and IDs, and checks the entire 401 and 403 bodies. Both negative
cases are covered. All 7 runner tests and the corrected headed Edge run passed
(30.43 s including cleanup). Builds and application suites were unchanged.
