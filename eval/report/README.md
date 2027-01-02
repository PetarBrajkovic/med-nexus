# E09: Rebuild the thesis tables offline

From `eval/`, use Python 3.12+ (the published [tables](RESULTS.md) were built
with Python 3.14.7). Set these variables to your **private** copies or point
them at a stable, read-only archive:

| Variable | Private input |
| --- | --- |
| `archive` | E07 archive root, containing `data/pqal` and `runs/e07-json-safe` |
| `human_csv` | Original partially reviewed E07 CSV (20 ratings, 79 blanks) |
| `judge` | Private review directory containing `order.json` and `blind/` |

In Bash, rebuild into a fresh temporary directory outside Git and the input
archive. No credentials, services, model calls or new judgments are needed.

```bash
set -e
out=$(mktemp -d)
for copy in first second; do
  python report/build.py "$archive/data/pqal" "$archive/runs/e07-json-safe" \
    "$human_csv" "$judge/order.json" "$judge/blind" > "$out/$copy.md"
done
cmp "$out/first.md" "$out/second.md"
cmp "$out/first.md" report/RESULTS.md
python -m unittest discover -s tests
```

The report reads committed run rows, not saved metrics. It checks the frozen
settings with [E08](../statistics/README.md) and requires all 500 answer pairs
and 400 scored retrieval questions per arm. It rebuilds the E07 sample from
saved RAG responses with seed 99. A transient CSV is removed when validation
finishes; no input file is written. The human copy must match the regenerated
question and finding IDs, sample order and all non-label cells. The shuffle
must match `Random(101).shuffle` on offsets `0..98`; blinded IDs `1..99` address
positions in that permutation. Each saved claim and ordered verbatim passage
list must match its original sampled finding. `blind/set1.json` through
`set9.json` hold 11 rows each; `blind/decisions.json` must give exactly one
valid label per ID. The report does not rerun the judge or turn the AI ratings
into a human CSV. These checks establish consistency of the saved inputs, not
independent authentication of who assigned a label. A validation error
exits nonzero without emitting a partial report.

## Provenance and interpretation

- **Dataset:** the original 1,000 labeled PubMedQA (PQA-L) questions, at the
  version pinned in [E01](../dataset/README.md). MedNexus uses its own split
  (seed 94), with 500 tune and 500 report questions and 100 held-out golds in
  each split. This is one biomedical QA dataset with `yes`/`no`/`maybe` targets,
  not a test of clinical decisions, broad evidence synthesis, other corpora,
  or typical clinician questions. Indexed gold titles can be near copies of
  benchmark questions, contributing to high retrieval scores.
- **Corpus and cutoff:** E07 verified 10,715 documents (800 retained golds
  and distractors; one unavailable non-gold neighbor excluded). A removed
  gold is only a proxy for absence of evidence. The fixed cutoff
  `5.864860534667969` maximized held-out F1 on tune, using hybrid + rerank
  at k=8 for calibration. E09 does not rebuild the corpus or tune again.
- **Answer comparison:** both arms used `medgemma2:e4b-q4_K_M`, temperature
  0, generation seed 42, `decision: true` and `top_k: 8`. The baseline
  used `af991dbe343694d8611871f6b3b8f5d51060d1ee`; final evaluation RAG used
  `10f001a72d0df90011f559664aec61461ed999fa`. Two report questions were exposed
  in smoke debugging and seven more during post-freeze RAG revisions; see
  the nine IDs and protocol changes in the [E07 runbook](../experiments/README.md).
  The final run replaced all original RAG rows; the baseline retained 107
  original rows and resumed on its original revision. This comparison is
  not an untouched holdout or a retrieval-only causal estimate. Service
  failures were not counted as abstentions; incomplete pairs cannot publish.
- **Uncertainty:** bootstrap intervals describe variation conditional on
  the saved responses, split, sample and ratings, not rerun variability or
  generalization. E08 draws questions with replacement, sharing draws across
  arms; E09 resamples whole answers for AI citation support. McNemar uses
  paired binary outcomes, with no multiple-comparison correction. AI ratings
  are exploratory and the partially rated human subset is not a validation set.

## Publication boundary

Checked the [pinned PubMedQA MIT license][pqal-license], [NLM data terms][nlm]
and the [MedGemma 2 model terms][model]. PubMedQA's MIT license does not
clear third-party PubMed abstracts for redistribution. This directory
publishes code, methods and aggregate estimates only, not model weights or
training data. Keep manifests, prompts, answers, passages, blind inputs,
per-finding labels, rationales, source paths and run configurations private.
Never commit credentials or use the raw files as fixtures. Before publishing
updated tables, inspect the generated Markdown and staged diff for raw content,
local paths and secrets.

[pqal-license]: https://github.com/pubmedqa/pubmedqa/blob/1cbae8e92f72f20c8d3747cbb3bf5bc53554d997/LICENSE
[nlm]: https://www.nlm.nih.gov/databases/download/terms_and_conditions.html
[model]: https://developers.google.com/health-ai-developer-foundations/terms
