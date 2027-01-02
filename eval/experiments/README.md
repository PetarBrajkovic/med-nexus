# E07: frozen PubMedQA experiments

## Protocol declared before scoring

E04 needs both sets of PMIDs and exclusions to build and verify the corpus.
Only the 500 **tune** queries go to `/search` before freezing. Report text,
decisions and report metrics do not enter cutoff selection. As disclosed in
[E06](../answer_runner/README.md), report IDs 10201555 and 10331115 were used
in earlier smoke debugging. This is not a completely untouched test set.

Predict abstention for empty results or first score **strictly below** the
cutoff. Maximize F1 for the 100 tune held-outs as positives. Enumerate unique
scores and the next representable float above the maximum; ties take the
lowest candidate. Fail if all results are empty. Use hybrid + rerank at k=8
(pool 20), matching the first `/answer` gate, not E05's k=50 pool. Context
fitting and the model can still abstain later. Report actual abstentions,
not predictions from this proxy. The only fitted parameter is the cutoff.

## Procedure

From `eval/`, prepare [E01](../dataset/README.md) and the full disposable
[E04](../corpus/README.md) stack, including the SELECT-only reader, and install
`retrieval_runner/requirements.txt`. Reserve the machine for this experiment;
no other inference, imports, writers or benchmarks. Use one new ignored run
directory per experiment. Keep the stores, wiring, revision and weights fixed.
The operator must confirm these: `/health` cannot prove the cutoff or digest.

In Bash, set `stack` as in E04 for the actual disposable ports, `revision` to
the deployed Git SHA and `digest` to the exact selected Ollama manifest digest
from the isolated server. Use `medgemma2:e4b-q4_K_M`, generation seed 42,
temperature 0, split seed 94 and sample seed 99. No smoke, subset or alternate
model settings are supported. Stop on any nonzero exit.

```bash
set -e
runs=runs/e07
args=(data/pqal data/e04 "$runs" --revision "$revision" --model-digest "$digest")
live() {
  python -m corpus verify data/pqal data/e04 "${stack[@]}" &&
  python -m experiments "$1" "${args[@]}" --verified-exclusive "${@:2}"
}
live tune
export ANSWER_SCORE_CUTOFF=$(python -c 'import json,sys; print(json.load(open(sys.argv[1]))["calibration"]["cutoff"])' "$runs/frozen.json")
```

Restart only the isolated AI service with that exact environment value,
keeping its origin and collection unchanged. Confirm health. Then:

```bash
live retrieval
live answers --service-cutoff "$ANSWER_SCORE_CUTOFF"
python -m experiments replay "${args[@]}" --sheet "$runs/labels.csv"
python -m experiments replay "${args[@]}"
```

Repeat the same live command after interruption, including fresh verification.
Exit 2 means incomplete answers; retry missing responses, never score errors
as abstentions. If failures persist, keep diagnostics and stop. Never change
settings to fill gaps. The E03 checkpoints skip completed IDs. `tune/config.json`
precedes scoring; `frozen.json` pins the protocol, cutoff, hashes and tune raw
result digest before either report phase. Preserve E01, E04 plan and successful
verification for offline replay. Replay validates the freeze, rebuilds all six
E05 metric snapshots and requires 500 complete E06 pairs before writing
`summary.json`. Each retrieval arm requests all 500 IDs and scores 400;
held-out IDs do not contribute to recall or MRR. Indexed titles may closely
match questions. `timings.jsonl` records wall seconds for returned live phases
(including resumes, not interrupted processes); answer totals sum successful
request durations, not retries. Keep all raw rows and sheets local.

## E07 live corpus exception (before tuning)

Two Rust import attempts and a direct PubMed fetch left PMID 38064889
unavailable. It was a neighbor of 25280365, not a gold. Preserve the original
10,716-ID plan, journal and failed verification in `data/e04`. For this run
only, use `data/eligible` instead of `data/e04` in `args`, and replace the
`corpus verify` line in `live` with:

```bash
python -m experiments.eligible data/pqal data/e04 data/eligible --isolated &&
```

This reads both stores afresh and requires exactly that one missing distractor
under the original plan, then exact membership under the separately derived
10,715-ID plan. It records the source hash and exclusion. No replacement,
changed question set, relaxed gold exclusion or synthetic import receipt.

## Answer protocol amendment after interruption (#100)

The original run stopped with 67 RAG and 107 baseline rows after 41 RAG
HTTP 503s. Diagnostics on report IDs 10401824, 10473855, 10605400 and
10922093 showed grouped markers and output truncation. Disclose this report
exposure and the post-freeze format change with any comparison. This is an
amended evaluation, not an untouched confirmation of the original protocol.
No label-based tuning. Keep the original freeze, cutoff, data, retrieval,
weights, seeds and decoding settings. Do not count errors as abstentions.

Use `--revision af991dbe343694d8611871f6b3b8f5d51060d1ee` as before.
For the amended comparison only, append
`--rag-revision fb16321b63796bd023bef792f55ec1acb806d527` to both answers
and replay. Before starting, copy only the validated original `no-rag/`
directory unchanged into a fresh `report-answers-v2/`. Never import old RAG
rows. Run `live answers --service-cutoff "$ANSWER_SCORE_CUTOFF" --arm rag`
with the revised service, then `--arm no-rag` with the original service.
Restore the identical stores, check the deployed revision and run eligible
verification before each invocation. Each arm pins its own service revision;
all other parameters must agree. Exit 2 refers to missing rows in the active
arm; three errors stop that invocation for inspection. Replay still requires
all 500 pairs. Use a fresh `labels-v2.csv`; results go to `summary-v2.json`.

Only evaluation RAG generation changes. Each supported answer and its one
or two findings are bounded claims with explicit source arrays. The service
renders selected answer sources as separate markers, never guesses missing
sources, and still rejects malformed or out-of-range claims. An explicit
negative evidence flag still yields abstention. Diagnostic calls are unscored.

## Human review

Open the UTF-8 CSV as text. For each key finding, compare it only with its
`cited_chunks`. Enter `supported` for complete support, `partial` for incomplete
support or a missing qualification, `unsupported` for absent or contradictory
support. Do not use the gold decision. Preserve IDs and all other columns.
See [E06](../answer_runner/README.md) for the seeded sample of up to 50
non-abstained answers and citation joins. Never overwrite a sheet or infer labels.

Run `python -m unittest discover -s tests` for the standalone suite, or add
`-p test_experiments.py` to exercise the offline synthetic workflow only.
