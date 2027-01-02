# Batch 024: offline uncertainty and comparisons (#101)

Base `9ee0d56`, implementation `0b5268c`, integration merge `3182434`.
No app changes, archived data, labels, thesis tables (#102) or #103 work.

1. From `eval/`, use the [022 setup](022-eval-runners.md) and run
   `python -m unittest discover -s tests`. For the data-free demo add
   `-p test_statistics.py`. For real data follow the [CLI](../../eval/statistics/README.md)
   with `archive` pointing to the private [023 archive](023-frozen-evaluation.md).
2. `statistics/report.py` checks saved configurations, replays answers and
   resolves retrieval hits by question. It needs no live service. It does
   not reverify the corpus or refit the cutoff.
3. `statistics/inference.py` shares question draws within each comparison.
   Retrieval excludes held-out questions; overall accuracy counts abstentions
   as incorrect. Missing responses are not discordances. With complete human
   labels, resample whole answers so related findings stay together.

Python 3.14: pip check, 79 tests and diff check passed. Integration reproduced
worker JSON byte-for-byte (seed 101, 5,000 draws); worker matched all 42
point estimates to E07. All 61 exact McNemar tests had complete pairs.
Of 500 pairs, 137 were correct only with RAG and 60 only without. These
arms used different revisions after report exposure; do not attribute the
change to retrieval alone. Title overlap and 60 unadjusted exploratory
retrieval comparisons limit interpretation. Faithfulness remains null:
label a copy of the 99 findings from 50 answers before #102.

Budget through independent review dispatch: stopped launch, replacement
worker and full review (3/4). No worker slot left. No focused recheck used.
