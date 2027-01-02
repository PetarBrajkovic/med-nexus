# Batch 023: frozen evaluation (#100)

Base `4ff85fd94adbf07cc3b6fc716a7490c989a18ea7`. Implementation: `ebb6bb2`
(freeze and replay), `af991db` (eligible inventory), `fb16321` (structured
claims), `69610b3` (separate answer revisions), `10f001a` (JSON-safe claim
grammar). Integration merge `a17c481`. No raw data, labels, #101 statistics,
#102 tables or #103 verification included.

## Follow the data

1. `eval/experiments/eligible.py` verifies both stores. One unavailable
   non-gold distractor (PMID 38064889) was excluded with approval. Original
   failed verification retained. Verified 10,715 documents, 17,868 points,
   800 retained golds and all 200 held-out golds absent across disjoint splits.
2. `eval/experiments/__init__.py` freezes hashes, seeds and settings. The
   500 tune scores selected 5.864860534667969 (maximum held-out F1, lowest
   cutoff on ties). `__main__.py` replays six retrieval arms, each 500
   queries and 400 scored. Titles can closely match the questions.
3. `ai-service/app/answer.py` bounds model-selected claims and citations
   for evaluation RAG only. `eval/answer_runner/runner.py` resumes each arm
   independently. After grouped citations, truncation and malformed JSON,
   the final run regenerated **all** RAG rows. The unchanged baseline kept
   107 rows and generated 393 more on its original service. The cutoff was
   not refitted. This is an amended comparison, not an untouched holdout or
   a retrieval-only causal estimate. See the [runbook](../../eval/experiments/README.md)
   for all nine exposed IDs, exact revisions, corpus exception and replay.

## Checks and next steps

Use Python 3.12+ with the [evaluation setup](022-eval-runners.md) and the
AI service requirements. From `eval/`, `python -m unittest discover -s tests`
passed 73 tests. From `ai-service/`, `python -m pytest -q` passed 241 offline;
all seven skipped tests passed separately with `-m qdrant` and an isolated
`QDRANT_TEST_URL`. Both pip checks passed. Rust and frontend unchanged.

Live isolated run: 500 complete pairs, zero missing, successful repeat
without new rows. Counting abstentions as incorrect: RAG 286/500 (98
abstentions), baseline 209/500 (none). Successful request times totalled
2,750.5 s and 778.9 s respectively, including the retained baseline rows.
Integration replay on a private copy reproduced `summary-v2.json` and blank
`labels-v2.csv` byte-for-byte without changing raw rows. Verified a separate
37-file private archive. Keep it outside Git and retain it for #101 and #102.
For a data-free demo run the eval suite with `-p test_experiments.py`.

Human review remains: label 99 findings from 50 sampled answers on a copy
using only cited passages. No faithfulness result yet. Next: #101 paired
uncertainty and comparisons. Budget through independent review dispatch:
one #100 worker, one review (2/4); no corrective worker or focused recheck.
