# Batch 017 — S4 live verification

Planned row 017, [#87](https://github.com/PetarBrajkovic/med-nexus/issues/87) only.
Base `26455bf`, worker `4c61bb9`, integration `45629f1`. Nothing excluded.
No application changes. Dispatch: one initial worker and one independent review;
no correction or recheck used at submission.

## Reproduce and inspect

Run the [S4 README block](../../README.md#s4-browser-smoke-sessions-roles-and-cross-store-deletion)
in Windows Git Bash with the documented private NCBI setting, cached model,
Edge and free smoke ports. Adjust the executable paths. Watch the reader upload
a generated PDF, the admin find its original passage and import one PMID,
then promotion, logout and deletion. No existing service needs stopping.

Read `scripts/s4-smoke/verify.py` from `main` to `checks`. The runner reuses
S1–S3 process isolation and fixtures. Two Edge contexts keep cookies separate;
API requests with those cookies distinguish server authorization from UI hiding.
`inventory` compares small disposable stores directly rather than trusting a
success response. `test_verify.py` checks that missing baselines, leftovers,
collateral changes and the wrong denial reason fail the verification.

## Evidence

- Integration: `npm ci`, `npm test` (111), `npm run build`, offline SQLx
  `cargo build --locked`, `pip check`, `python scripts/s4-smoke/test_verify.py -v`
  (5) and `git diff --check` passed. Worker also passed 38 Rust tests
  (`cargo test --locked --test identity --test http --test admin`).
- Headed Edge passed twice: worker 24.68 s, integration 26.03 s including
  cleanup. Registration and login worked; wrong password failed. The admin
  saw the reader's PDF in 7.76 s. Eight denied writes returned 403 without
  domain changes. Admin import indexed one abstract in 3.44 s.
- The next profile request on the same session showed admin. Logout removed
  the cookie and MySQL session. Both replay requests returned 401. Deletion
  removed only the target document, sections, file and points; the unrelated
  PubMed quote remained searchable. Owned services exited, temporary stores
  were removed and all six ports were free.

No product defect reproduced. Live PubMed availability is required. This is not
an idle-expiry, concurrent-write or mid-deletion failure test. Revisit session
revocation versus role refresh when adding private history and audit in S5.
