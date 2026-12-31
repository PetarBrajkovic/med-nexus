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

1. Use the parent's **disposable** E04 setup. Verify the frozen PubMed-only
   inventory and no held-out gold abstracts, and check that the local Python
   service points to that inventory's separate Qdrant collection. Stop imports
   and mutations before running. Do not use dev or shared stores. `--disposable`
   is an explicit operator confirmation, not an isolation or corpus verifier.
2. Provision a separate MySQL account with only `SELECT` on the disposable
   schema's `documents` table. Set `EVAL_MYSQL_USER` and `EVAL_MYSQL_PASSWORD`
   in the environment without printing them or saving them in run files. The
   runner connects only to `127.0.0.1`; its only database lookup is one
   parameterized `SELECT` per nonempty response, using the `BINARY(16)` UUID
   keys of indexed PubMed rows. Install the optional driver in the eval venv.
3. Set `AI_PORT`, `MYSQL_PORT` and `MYSQL_DATABASE` to the disposable targets
   and `CORPUS_LIST` to E04's frozen list. Use the E01 output directory (here
   `data/pqal`, containing `report.jsonl` and `metadata.json`). In Bash:

   ```bash
   python -m pip install -r retrieval_runner/requirements.txt
   corpus_sha=$(sha256sum "$CORPUS_LIST" | cut -d ' ' -f 1)
   python -m retrieval_runner data/pqal report retrieval-smoke --limit 2 \
     --revision "$(git rev-parse HEAD)" --corpus-sha256 "$corpus_sha" \
     --ai-url "http://127.0.0.1:$AI_PORT" --mysql-port "$MYSQL_PORT" \
     --mysql-database "$MYSQL_DATABASE" --disposable
   ```

4. Check that all six `runs/retrieval-smoke-<mode>-<off|on>/` folders have the
   same two IDs, the expected flags, raw chunk scores and UUID-to-PMID mappings.
   Compare one mapping with the disposable inventory. Inspect `metrics.json`
   for the scored and held-out counts and any document shortfalls. Rerun the
   same command with unchanged inputs to exercise resume (no new `/search`
   requests or UUID lookups for completed rows). Smoke output is not a thesis
   result. Confirm the demo corpus has indexed hits for at least one smoke
   question so this also exercises MySQL mapping.

## Reading and resuming results

- Each arm is one E03 run. `config.json` records request flags (`top_k: 50`,
  `retrieval`, `rerank`), retrieval model tags, revision, split and seed,
  non-secret targets and manifest/selection/corpus digests. Keep the verified
  inventory, models and targets fixed: digests identify inputs but don't prove
  what is loaded in the services.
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
