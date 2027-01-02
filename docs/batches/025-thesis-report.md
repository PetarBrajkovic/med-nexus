# Batch 025: offline thesis report (#102)

Base `ea960cf`, implementation `4ce58a3`, integration merge `9538089`.
Only the aggregate [tables](../../eval/report/RESULTS.md), rebuild code,
methods and tests are included. No live services, raw inputs, new judgments,
application changes or #103 verification.

1. Read [the methodology](../PLAN.md#6-evaluation-plan--the-thesis-contribution)
   and [rebuild instructions](../../eval/report/README.md). From `eval/` use
   the [022 setup](022-eval-runners.md). Data-free demo:
   `python -m unittest discover -s tests -p test_thesis_report.py`.
2. `report/build.py` replays E08 from E07 rows. `citations.py` reconstructs
   the sample and checks the shuffle, passages and decisions. Human blanks
   are not votes. `tables.py` renders the aggregate report; reproduce it
   with the private archive, human CSV and blinded review inputs only.
3. Of 500 pairs, overall accuracy was 57.2% vs 41.8%. Different revisions
   and prior report exposure prevent attributing this to retrieval alone.
   The external judge rated 90/99 supported. Agreement on 18/20 findings
   from a single-class convenience subset does not validate the judge.
   See the tables for uncertainty and retrieval and held-out limitations.

Integration: Python 3.14, pip check, `python -m unittest discover -s tests`
(84 passed), diff check and privacy comparison passed. Two socket-blocked
rebuilds matched the tracked Markdown byte for byte and input hashes stayed
unchanged. Keep inputs private; only aggregate outputs are for publication.

Budget through review dispatch: one #102 worker and one independent reviewer
(2/4); no correction or focused recheck used.
