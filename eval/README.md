# MedNexus evaluation run storage

This standalone tool saves the inputs and outputs of an evaluation run so it can
resume or be scored offline. It does not call a service, import a corpus or
implement benchmark metrics. See [PLAN §6](../docs/PLAN.md#6-evaluation-plan--the-thesis-contribution)
and [the evaluation design](https://github.com/PetarBrajkovic/med-nexus/issues/17).

## Environment

From `eval/`, use Python 3.12 or newer. Storage and tests have no third-party
packages. Create an isolated environment and run discovery:

```sh
python -m venv .venv
```

Activate it (`. .venv/bin/activate` in a POSIX shell or
`.venv\Scripts\Activate.ps1` in PowerShell), then run:

```sh
python -m pip install -r requirements.txt
python -m unittest discover -s tests
```

## Run files and resume

Use `RunStorage(Path("runs"), run_id, config)` once per active writer. A run ID
starts with a lowercase ASCII letter or digit and may also contain `_` or `-`.
Choose a new ID for a different configuration. The run contains:

- `config.json`: immutable `revision` (Git SHA for a real run), `model` (the
  exact model tag), `split` (`tune` or `report`), `seeds` (named integers), and
  `flags` (a JSON object containing every effective request flag and other
  non-secret run settings needed for comparison, not just overrides).
- `results.jsonl`: one UTF-8 JSON object per line with a nonempty string
  `question_id` and the raw response JSON object under `response`. Save the
  response without reshaping it. For example, `/search` returns `chunks`, not
  `hits`; see the [API contract](../docs/api-contract.md). The runner joins these
  rows to its manifest by `question_id`; question IDs and PMIDs stay strings.
- `metrics.json`: a score snapshot supplied by the caller via `write_metrics`.
  It first appears when scores are saved. Recompute it from replayed rows after
  adding results; storage does not compute scores or refresh the snapshot.

On resume, configuration must match (JSON object key order does not matter).
Use `is_completed(question_id)` before making a request, then save a completed
response with `append_result(row)`. A repeated ID returns `False` and preserves
its first row. Don't save failed requests as completed responses.

A trailing newline commits a row. A crash before the newline can leave a
partial row; reopening with the same configuration drops only that suffix, so
its question can be retried. Read-only `iter_results(run_dir)` yields committed
rows in append order without repairing the file. A malformed or duplicate
newline-terminated row raises an error during resume and when replay reaches
it. Don't publish partial replay output if iteration fails. Config and metrics
are written through a same-directory temporary file and replaced after flushing.

Use only one writer instance per run, and replay against a stopped writer or
stable copy. There is no locking, concurrent-writer support or guarantee against
power loss or filesystem corruption. After an I/O error, discard the writer
instance and reopen the run to recover. Keep the manifest, corpus and service
settings fixed when resuming; storage compares the recorded configuration, not
live dependencies or the contents of the manifest or corpus.

## Offline example

From `eval/`, save this as `scratch/offline_example.py` (create `scratch/` if
needed), then run `python -m scratch.offline_example`. It needs no services or
credentials. These illustrative records are not benchmark data.

```python
from pathlib import Path

from run_storage import RunStorage, iter_results

runs = Path("runs")
config = {
    "revision": "offline-example",
    "model": "offline-example",
    "split": "report",
    "seeds": {"split": 21, "bootstrap": 96},
    "flags": {"retrieval": "hybrid", "rerank": True, "top_k": 50},
}
row = {"question_id": "123", "response": {"chunks": []}}
run = RunStorage(runs, "offline-example", config)
print(f"appended: {run.append_result(row)}")
run = RunStorage(runs, "offline-example", config)
assert run.is_completed("123")
assert not run.append_result(row)

rows = list(iter_results(runs / "offline-example"))
assert rows == [row]
metrics = {"questions": len(rows)}
run.write_metrics(metrics)
print(f"offline replay: {metrics['questions']} question")
```

The first invocation prints `appended: True`; later invocations print
`appended: False`. Each replays one question and saves the same count to
`runs/offline-example/metrics.json`.

## Controlled publication

`runs/`, `scratch/`, environments and temporary files are ignored by default.
Storage does not read credentials or environment variables into artifacts. The
caller must keep credentials, connection strings, tokens, private data and
patient data out of the config, response, metrics and run ID. Storage preserves
payloads as supplied; it is not a redaction layer.

Publish only selected final report runs after checking completeness and
reviewing each of `config.json`, `results.jsonl` and `metrics.json` for secrets,
private data, and permission to redistribute the inputs and returned evidence
text. With approval, force-add only the exact reviewed files and inspect the
staged diff before committing. Do not force-add the run tree, temporary or
local configuration files. Leave scratch and tune runs untracked.
