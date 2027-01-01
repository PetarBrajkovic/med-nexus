# Batch 022 follow-up: paired answers (#99)

Approved base `0c55a88`. Merge `b04cd4b` preserves only the prior #99 work
`4870712`; `5753f5e` adds verification and citation checks. The blocked
integration `5342d20`, service changes, #100, results and labels are excluded.

From `eval/` use the [Batch 022 setup](022-eval-runners.md) and run
`python -m unittest discover -s tests`. For an offline example add
`-p test_answer_runner.py -k test_cli_pairs_requests_retries_errors_and_exports_offline`.
For a live smoke use the same four IDs and disposable stores as Batch 022.
Follow the [answer CLI](../../eval/answer_runner/README.md) with `--smoke`
on corpus commands and answer run, report split, service port, cutoff 0 and
`--top-k 8`. Verify again before repeating the run. Replay needs no service.

- `runner.py` reuses the retrieval verification gate before opening either
  checkpoint. Both arms pin scope, target, plan, membership and document map.
  Keep service wiring and stores fixed: hashes cannot inspect live chunk text.
- `evidence.py` checks answer markers and finding references on receipt and
  replay. Only complete report pairs can export a seeded sample of up to 50
  non-abstained RAG answers with passages and blank labels. `metrics.py`
  excludes errors, not true abstentions, from overall accuracy.
- Python 3.14: 66 tests, pip check and diff check passed. Tests cover paired
  success, scoring, export, changed maps, malformed and conflicting markers.
  Disposable live smoke: 42 verified PMIDs, 74 points. Both no-RAG answers
  survived resume byte-identically. Run, resume and replay returned exit 2:
  two missing RAG responses, zero abstentions, no complete pairs. Stores removed.
- Before #100 investigate decision-mode MedGemma output on 10201555 and
  10331115. Direct `/answer` reproduced HTTP 503 invalid answer citations
  for both. Keep validation strict. No live benchmark or labels produced.

Original budget 8/8. New #99 authorization: one worker and one independent
review (2/4 through review dispatch). Original worktrees retained.
