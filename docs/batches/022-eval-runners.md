# Batch 022 — verified corpus and retrieval subset

Base `81a89f375737cc281e0215a1d7ed297182ec85ac`. Includes #97 `2f93f7b` and
#98 `4e9fe27` with correction `7f9855d`. Excludes #99 `4870712` (blocked).
The original combined candidate `5342d20` is not for landing. No application
changes, experiment results or labels included.

## Reproduce and inspect

From `eval/`, use Python 3.12+ in a fresh venv, install `requirements.txt`,
`corpus/requirements.txt` and `retrieval_runner/requirements.txt` with pip,
then run `python -m unittest discover -s tests`.

1. Freeze [E01](../../eval/dataset/README.md). For the small smoke, copy
   metadata.json and retain only tune IDs 10158597 and 10808977 and report
   IDs 10201555 and 10331115 in separate manifest copies. Follow the
   [corpus setup](../../eval/corpus/README.md) on disposable stores. Pass
   `--smoke` to freeze, import and verify. Inspect `plan.json`: neighbors
   come from every seed, then held-out golds are removed from the union.
   Preserve this plan because links can change. Only Rust writes documents.
2. Follow [retrieval](../../eval/retrieval_runner/README.md) with this tune
   subset, `--corpus-dir` pointing at those artifacts and `--smoke`. Run a
   fresh successful `corpus verify` before every invocation, including resume.
   Repeat the sweep with the same prefix. Compare the raw chunks, UUID map
   and document ranks in each arm. Verification binds both manifests, plan,
   scope, targets and membership to the run. Operators must still ensure
   service wiring and keep the stores unchanged; hashes do not check chunk text.

## Verification and blocked work

- Python 3.14, `pip check`, 53 tests and `git diff --check` passed. Offline
  coverage includes all 200 exclusions, failed verification and rebuilt maps.
- Windows smoke stack helpers, unchanged Rust and Python services, SELECT-only
  reader. Four real PQA-L seeds produced 40 distractors. After two exclusions,
  authenticated import and resume used one Rust job: 42 verified PMIDs, 74
  Qdrant points, no missing or leaked golds. Reused the frozen plan on fresh
  stores for the correction. All six arms scored one question and excluded one,
  with no top-ten shortfalls. Each recorded the verified document map hash;
  fresh verification and resume left the JSONL files byte-identical. Test
  services and temporary stores removed. No full live benchmark run.
- Full review blocked the comparison runners on missing corpus gates and #99
  on accepting conflicting citation markers during offline replay. Retrieval
  now requires successful E04 evidence. The answer branch still needs that
  gate and replay/export rejection tests for malformed or mismatched citations.
  Separately, direct decision-mode RAG calls for both report IDs at top_k 8,
  cutoff 0, returned HTTP 503 (invalid answer citations) with MedGemma. Resolve
  upstream without relaxing citation checks before #100. No labels inferred.
- Dispatch through focused recheck: three initial workers, three corrections
  (#97 and #99 quota interruptions, #98 review fix), one full review and one
  focused recheck, 8/8 calls. Preserve the blocked branches; #99 stays open.
