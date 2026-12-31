# Batch 021 (planned row 021) — offline evaluation foundations

Base `8213d4d4d268d02dc5148be9079d937e4c5eb9aa`. All three issues included:
#94 `aeba2fc`, #95 `5b1cb99`, #96 `7602bc9`. No benchmark data or results shipped.

## Reading order and demo

From `eval/`, follow [environment setup](../../eval/README.md) in a fresh Python
3.12+ venv. Run `python -m unittest discover -s tests`.

1. Follow [dataset acquisition](../../eval/dataset/README.md), then run
   `python -m dataset data/ori_pqal.json data/pqal` into a new directory.
   `dataset/__init__.py` validates the source records and assigns a seeded,
   non-stratified split. Keep string IDs and the held-out flags for later joins.
2. Run the [storage example](../../eval/README.md#offline-example) twice. Only
   the first invocation appends. `run_storage.py` uses one writer per fixed
   configuration and a newline as the commit boundary. Resume discards an
   incomplete suffix, not corrupt committed rows. Recompute snapshots after
   appending. Keep credentials out of payloads and review before publication.
3. Run `python -m unittest discover -s tests -p test_retrieval_metrics.py`.
   `retrieval_metrics.py` takes joined manifest rows and search responses,
   preserves service order for ties and ranks distinct PMIDs, not chunks.
   Missing UUID mappings stop scoring; absent gold scores zero. Per-question
   values support paired comparisons later.

## Verification and limits

Fresh Python 3.14.7 venv, offline requirements install, all 21 tests and
`git diff --check` passed. Two freezes of upstream PQA-L `1cbae8e` produced
byte-identical metadata and manifests: 1,000 unique IDs and golds, 500 per
split with 100 held out each. In a temporary integration check, stored synthetic
rankings for the 500 real tune IDs, reopened after 250 and replayed through the
scorer. Duplicated distractor followed by gold gave rank two, MRR 0.5, 400
scored and 100 excluded; the saved metrics matched. This tests the interface,
not retrieval quality. No app changes or live app calls in this offline row.

Dispatch through initial review: one worker each, one combined review, no
corrections or recheck. Next: #97 must exclude all 200 golds after neighbor
expansion and verify actual membership. #98 owns live search and UUID lookup;
#99 owns answer comparisons. No experiment or human labels inferred here.
