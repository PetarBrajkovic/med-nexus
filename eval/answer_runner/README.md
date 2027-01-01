# Paired PubMedQA answers and citation labeling

Run from `eval/` with Python 3.12+. The runner needs no extra packages.
It consumes the [E01 manifests](../dataset/README.md) and uses the existing
[E03 run storage](../README.md). It has no access to MySQL, Qdrant or Ollama;
its only service is the Python AI API on `127.0.0.1`. It does not start or
configure that service, import a corpus, tune a threshold or read credentials.

## Run and resume

First freeze and import the [E04 corpus](../corpus/README.md) on disposable
stores. Follow E04 for verification dependencies and reader credentials.
**Run a fresh successful verification before every run, including resume.**
Stop on failure even if an old report exists. The Bash example below uses
E04's example stack; substitute the actual ports, names and configured cutoff.
The revision must describe the running service (use `git rev-parse HEAD` only
if that is the deployed revision).
For a report run, #100 owns calibration and freezing those settings first.

```bash
python -m corpus verify data/pqal data/corpus-97 --isolated \
  --python http://127.0.0.1:18000 --rust http://127.0.0.1:13000 \
  --qdrant http://127.0.0.1:16333 --collection eval_97 \
  --mysql-port 13306 --database eval_97 &&
python -m answer_runner run data/pqal report-answers \
  --corpus-dir data/corpus-97 \
  --split report --revision "$(git rev-parse HEAD)" \
  --model medgemma2:e4b-q4_K_M --port 18000 \
  --corpus-id pqal-frozen-v1 --cutoff 0.25 --label-seed 99
```

Use separate manifests, stores, artifacts and run IDs for smoke tests. Add
`--smoke` to E04 freeze, import, verify **and** `answer_runner run` for that
scope. Otherwise the runner requires full `pubmedqa` verification. Smoke
results are not benchmark results.

Report IDs `10201555` and `10331115` were used to debug decision-mode
citation failures on the four-question smoke corpus. Disclose this exposure
when reporting results; neither is an untouched test example. The retrieval
arm now asks the model to assess evidence availability before giving a
verdict; the baseline has no evidence check. Use fresh run IDs and record
the new service revision rather than mixing generations across revisions.

Before opening checkpoints or calling `/health`, the runner checks E04's
`verification.json` against `plan.json`, both manifests, scope and PMID
membership. `--port` must match the verified Python origin. `--corpus-id` is
only a label. Both arms pin the entire verified target, scope, plan hash,
expected and actual PMID hashes and `document_map_sha256`. Reimporting with
new UUIDs or point counts requires a new run ID, even for identical PMIDs.
Check service wiring yourself and keep stores unchanged: these files cannot
prove live membership or verify passage text.

Each question gets the same `question`, `top_k` (default 8) and `decision: true`
in both arms; only `use_retrieval` changes. The runner checks the selected
model and its readiness via `/health` before making pending requests. The
current server pins the Ollama model, generation seed 42 and temperature 0;
seed and temperature are **not** `/answer` request fields. The runner records
those service constants, not overrides. `/health` cannot verify the revision,
corpus contents, cutoff, model digest, seed or temperature. Keep the server
build, model weights, corpus and settings fixed across both arms and resumes.
Record the actual corpus (excluding both splits' held-out gold documents) and
use one writer per run pair.

The pair has two independent checkpoints under `runs/report-answers/`:
`rag/` and `no-rag/`. Each contains `config.json` (including the manifest byte
hash and all request flags except the per-row question), `results.jsonl` (the
original response object, question ID and elapsed seconds), and `metrics.json`
(a per-arm score snapshot from the last finished invocation). A completed
response, even an explicit abstention, is not fetched again. A failed HTTP
request, timeout or malformed answer is reported by ID and arm on stderr and
is not appended as a completed response. Repeat the exact command to retry
missing responses. Torn last rows are recovered by E03. Changes to the
recorded config or manifest bytes require a fresh run ID. Completion is by
arm and question, so an interrupted pair keeps whichever arm finished first.

The CLI prints a JSON summary to stdout. Exit status `0` means both arms are
complete, `2` means responses are missing and metrics are provisional, and `1`
means a setup, storage, or export failure. Stderr diagnostics are not stored
in `results.jsonl`; offline a failed or unattempted response is simply missing.
If interrupted, recompute scores by replay rather than relying on the last
metrics snapshot.

## Replay and label offline

```bash
python -m answer_runner replay data/pqal report-answers
python -m answer_runner replay data/pqal report-answers \
  --label-sheet runs/report-answers/labels.csv
```

Replay checks that both arm configs match (aside from retrieval) and that the
selected manifest has the recorded hash. It requires a recorded E04 document
map digest, not live stores or a new verification. Pre-gate runs must be
rerun under new IDs. It reads committed rows and recalculates
metrics without making requests or rewriting the run snapshots. Compare arms
as report results only when `missing_pair_count` is zero. The summary gives
per-arm counts and `paired_count` so that partial coverage is visible.

Live, resume and replay (including export) validate the same citation rules.
Use separate positive markers like `[1][2]`, never `[1] [2,3]`. A marker in
finding text must also appear in that finding's structured citations. Invalid
live responses, including HTTP 503, remain missing; invalid saved rows stop
replay before scoring or writing a sheet.

- **Accuracy (abstention wrong):** correct decisions divided by valid responses.
  **Answered-only accuracy:** the same numerator over non-abstained responses.
- **Macro-F1:** unweighted mean of the `yes`, `no` and `maybe` F1 scores;
  abstentions are false negatives for their gold class. A class with no gold or
  predicted instances contributes zero. There is no score if no response is valid.
- **Abstention rate:** explicit abstentions over valid responses. A true
  abstention is an explicit abstention on a held-out question. **Precision**
  divides true abstentions by explicit abstentions; **recall** divides true
  abstentions by held-out questions with valid responses. Zero denominators
  produce `null`. Missing responses are never abstentions or scored decisions.

For a complete **report** pair, export samples up to 50 non-abstained RAG
answers without replacement, ranking IDs by the SHA-256 of `seed:question_id`
with the ID as a tie breaker. The no-RAG arm has no evidence to label. Each
key finding in the sample gets one row. The `cited_chunks` JSON cell lists its
markers and original chunks in finding citation order; the join uses the
marker and `(document_id, chunk_index)`, not array position. An answer with
no findings yields no claim rows. The file is UTF-8; import IDs and free text
as text in your spreadsheet. Formula-looking question, answer or finding text
is apostrophe-prefixed for display (the raw response is unchanged).

Set `label` to `supported` if the cited chunks substantiate the whole finding,
`partial` if they support only part or omit an important qualification, and
`unsupported` if they do not substantiate it or contradict it. Read the finding
against its cited chunks, not against the expected decision. Export refuses to
overwrite a sheet to protect existing labels. Keep raw responses and sheets
local unless approved for redistribution; original passages may be restricted.

## Reproducible offline demo

```bash
python -m unittest discover -s tests -p test_answer_runner.py \
  -k test_cli_pairs_requests_retries_errors_and_exports_offline
python -m unittest discover -s tests
```

The first command exercises the same CLI entry point with a three-question
synthetic report manifest and a test-only HTTP transport. It verifies an
incomplete run, retries only missing arm/question pairs, then replays and
exports a four-finding sheet with verbatim evidence. No benchmark download,
services, credentials or shared stores are needed.
