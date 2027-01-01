# Retrieval comparisons (E05)

From `eval/`, use Python 3.12+. The runner calls the local Python `/search`
endpoint directly. It sweeps dense, sparse and hybrid retrieval, each with and
without reranking, over the **same** E01 question IDs in manifest order. E07
owns the full frozen experiments; use `--limit` for integration smoke only.

## Offline check

```sh
python -m unittest discover -s tests -p test_retrieval_runner.py
```

The test `test_all_arms_persist_identical_question_sets_and_document_metrics`
uses temporary E03 artifacts and hand-checks a gold at ranks 2 and 11, a held-out
question, document shortfalls and a replay without any new requests/lookups.
No services, credentials or extra packages are needed for discovery.

## Parent integration smoke

1. Use the parent's [disposable E04 setup](../corpus/README.md), not dev or
   shared stores. For this example, run `python -m corpus freeze` and
   `python -m corpus import` with `--smoke`, using `data/pqal-smoke` as the
   manifests and `data/corpus-smoke` as the artifact directory. The manifest
   directory must contain both E01 JSONL splits and `metadata.json`. Confirm
   Python points to the exact disposable Qdrant collection and stop mutations. `--disposable` is an operator
   confirmation, not proof of service wiring or isolation.
2. Use a separate MySQL account with only `SELECT` on the disposable schema's
   `documents` table. Set `EVAL_MYSQL_USER` and `EVAL_MYSQL_PASSWORD` without
   printing them or saving them in run files. The runner connects only to
   `127.0.0.1`; it uses one parameterized `SELECT` per nonempty response, using
   the `BINARY(16)` UUID keys of indexed PubMed rows.
3. **Before every invocation, including resume, require a fresh successful
   `corpus verify` on the same stack and manifests.** Pass the E04 artifact
   directory via `--corpus-dir`; there is no `--corpus-sha256` override.
   The runner reads `plan.json` and `verification.json` and checks their
   agreement with both manifests, scope, PMID membership and CLI targets
   before making requests. For example, in Bash (use your disposable ports
   and names):

   ```bash
   python -m pip install -r retrieval_runner/requirements.txt
   manifests=data/pqal-smoke
   corpus_dir=data/corpus-smoke
   ai_url=http://127.0.0.1:18000
   mysql_port=13306
   database=eval_97

   python -m corpus verify "$manifests" "$corpus_dir" --smoke --isolated \
     --python "$ai_url" --rust http://127.0.0.1:13000 \
     --qdrant http://127.0.0.1:16333 --collection eval_97 \
     --mysql-port "$mysql_port" --database "$database" &&
   python -m retrieval_runner "$manifests" report retrieval-smoke --limit 2 \
     --revision "$(git rev-parse HEAD)" --corpus-dir "$corpus_dir" --smoke \
     --ai-url "$ai_url" --mysql-port "$mysql_port" \
     --mysql-database "$database" --disposable
   ```

   `--smoke` explicitly opts into E04 `scope: "smoke"`; without it the runner
   requires `scope: "pubmedqa"`. `--limit` only selects questions; it cannot
   opt into a smoke corpus or bypass verification. E07 owns the full runs.

4. Check that all six `runs/retrieval-smoke-<mode>-<off|on>/` folders have the
   same two IDs, the expected flags, raw chunk scores and UUID-to-PMID mappings.
   Compare one mapping with the disposable inventory. Inspect `metrics.json`
   for the scored and held-out counts and any document shortfalls. Rerun the
   verify-and-run pair with unchanged inputs to exercise resume (no new
   `/search` requests or UUID lookups for completed rows). Smoke output is not
   a thesis result. Confirm the demo corpus has indexed hits for at least one
   smoke question so this also exercises MySQL mapping.

## Reading and resuming results

- Each arm is one E03 run. `config.json` records request flags (`top_k: 50`,
  `retrieval`, `rerank`), retrieval model tags, revision, split and seed,
  the E04 target and scope, manifest and selection digests, and
  `plan_sha256`, `expected_pmids_sha256`, `actual_pmids_sha256` and
  `document_map_sha256`. An import that changes UUIDs or point counts cannot
  resume the old run, even with identical PMIDs; use a new run prefix. Keep
  the verified inventory, models and targets fixed. The runner checks evidence
  files, not live membership, wiring or chunk contents. Never run after a failed
  verify or a store change, even if an older report is still present.
- Each `results.jsonl` row preserves the raw `/search` response, including
  score and response order; the saved UUID-to-PMID map allows replay without
  querying MySQL. Missing or null PMIDs are evidence errors, not misses. An empty
  chunk list is a valid result. The row records the unique PMID count and the
  deficit from ten. A shortfall never triggers padding or a larger retrieval.
- `metrics.json` has E02 aggregates and per-question ranks, recalls and
  reciprocal ranks, plus nonzero `document_shortfalls` by question ID. E02
  collapses chunks by first PMID occurrence. MRR uses the entire returned
  document ranking; Recall@k uses only its cutoff. Held-out questions may have
  retrieval rows and shortfalls but no Recall or MRR contribution.
- HTTP transport failures and 429/502/503/504 receive at most three attempts
  total, with 1 s then 2 s backoff and a 60 s request timeout. Other HTTP errors,
  invalid results and failed MySQL lookups stop the sweep without marking the
  affected question complete. Fix the cause and rerun with the same options.
  Don't treat a subset of completed arms as a finished sweep. Don't reuse a
  run prefix for changed inputs or run concurrent writers with the same prefix.
- Scratch runs are ignored. Review evidence text and publication permissions
  before sharing any raw rows (see [E03 storage](../README.md)). Near-identity
  of PubMedQA questions and gold titles is a limitation, not corrected here.
