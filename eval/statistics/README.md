# E08: offline report statistics

From `eval/` with Python 3.12+, point `archive` at the private E07 archive.
Write stdout to a new private file **outside** the archive and Git:

```bash
python statistics/report.py "$archive/data/pqal" "$archive/runs/e07-json-safe" \
  --seed 101 --draws 5000 > "$HOME/e08.json"
```

The script reads the frozen protocol, report manifest, configs and committed
JSONL rows, not refreshed metrics or a live service. It uses `report-answers-v2`
with `amendment.json` for the revised comparison, or `report-answers` for
original runs. All arm files must exist. It checks report settings and IDs,
not independent corpus or tune verification. Keep E07's limitations with the
tables: amended RAG and original baseline are different service revisions,
not a retrieval-only intervention. Report questions were exposed during
revisions; title overlap can inflate retrieval scores.

- Each bootstrap draw samples sorted question IDs with replacement, sharing
  the draw across arms and metrics. Answers use all report IDs; retrieval
  excludes held-out golds. Missing responses are omitted, not failures.
  Each metric gives its estimate, denominator, number of defined draws and
  inclusive linearly interpolated 2.5th/97.5th percentiles. Undefined results
  are null. Macro-F1 reports valid response count and follows E06's fixed
  three classes (zero for an absent class); abstentions count as incorrect
  for overall accuracy and are excluded only from answered-only accuracy.
- McNemar uses complete pairs for overall accuracy and every pair of retrieval
  arms at each cutoff. `left_only_correct` and `right_only_correct` are the
  discordants (hits for retrieval). Exact two-sided binomial p-values are
  **unadjusted**; no discordance gives 1, no pairs gives null. Treat the
  60 retrieval tests as exploratory, not independent confirmations.
- Add `--labels /private/labeled-copy.csv` only for a human-reviewed E07
  sheet. Preserve all columns except `label`, including row order. A temporary
  regenerated sample checks the copy. Missing, blank or incomplete labeling
  yields counts but no faithfulness scores. Complete labels yield the three
  finding proportions; resampling draws whole answers with findings and
  keeps every finding together, recomputing the total finding denominator.

Run `python -m unittest discover -s tests -p test_statistics.py` for fixtures.
