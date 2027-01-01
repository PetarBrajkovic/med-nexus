# Build and verify an isolated evaluation corpus

This is the PubMedQA corpus workflow for [#97][issue]. It uses both frozen
[E01 manifests](../dataset/README.md): 500 tune and 500 report rows, with 100
held-out questions in each. Both the retained and held-out gold PMIDs are
seeds. The Python resolver requests ten similar articles per seed; requesting
one seed at a time preserves which links came from which seed. If PubMed
returns fewer, the plan records the shortfall without inventing distractors.
The builder deduplicates the union of seeds and neighbors, subtracts all 200
held-out gold PMIDs, then freezes the exact IDs sent to Rust.

[issue]: https://github.com/PetarBrajkovic/med-nexus/issues/97

## Disposable stack only

Use a separate local Rust API and Python AI service, a disposable MySQL schema,
and a disposable Qdrant collection on dedicated local instances. Follow the
[backend setup](../../backend/README.md) and
[AI service setup](../../ai-service/README.md); do not point at the app or a
shared development store. Example configuration:

| Component | Settings |
| --- | --- |
| MySQL | TCP `127.0.0.1:13306`; new schema `eval_97` |
| Qdrant | HTTP `127.0.0.1:16333`; separate storage directory |
| Python | `AI_HOST=127.0.0.1`, `AI_PORT=18000`, `QDRANT_URL=http://127.0.0.1:16333`, `QDRANT_COLLECTION=eval_97`; set `NCBI_EMAIL` privately |
| Rust | `BIND_ADDR=127.0.0.1:13000`, `PYTHON_URL=http://127.0.0.1:18000`, `DATABASE_URL` pointing at the disposable schema; seed a local admin |

Rust runs migrations and Python creates the collection at startup. Give Rust
its own schema-scoped database account. Once `documents` exists, provision a
separate verification account with only `SELECT` on `eval_97.documents` and
no write grants. Set `EVAL_MYSQL_USER` and `EVAL_MYSQL_PASSWORD` for that reader;
set `EVAL_ADMIN_EMAIL` and `EVAL_ADMIN_PASSWORD` for the Rust admin. Supply
credentials privately through the environment, not in commands or artifacts.
`verify` only needs the reader credentials.

Check that the running services use the exact pair of stores passed to the
CLI. The CLI checks distinct numeric loopback ports, `eval_` names, and that
both stores are empty before the first import. Those checks cannot prove
service wiring or exclusivity; `--isolated` is the operator's attestation.
Use one corpus writer and no other import, upload, delete, or direct store
writer. Keep the verified stores unchanged during experiments.

## Reproducible CLI

Run from `eval/` in its Python 3.12+ environment. Generate `data/pqal` using the
E01 README. Keep corpus artifacts under the Git-ignored `data/` directory.
The Bash example uses the disposable configuration above:

```bash
python -m pip install -r corpus/requirements.txt

python_url=http://127.0.0.1:18000
stack=(--python "$python_url" --rust http://127.0.0.1:13000
       --qdrant http://127.0.0.1:16333 --collection eval_97
       --mysql-port 13306 --database eval_97 --isolated)

python -m corpus freeze data/pqal data/corpus-97 --python "$python_url"
python -m corpus import data/pqal data/corpus-97 "${stack[@]}"
python -m corpus verify data/pqal data/corpus-97 "${stack[@]}"
```

Stop at any failed command. For a smaller live smoke, use separate manifests,
a separate artifact directory and fresh disposable stores. Put at least one
retained and one held-out gold in each manifest and pass `--smoke` on all
three commands. A smoke report has `scope: "smoke"` and is never experiment
evidence. The offline checks require neither services nor credentials:

```bash
python -m unittest discover -s tests
```

## Evidence and recovery

- `neighbors.json` checkpoints successful resolutions, keyed by seed. After a
  resolver failure rerun `freeze` with the same manifests, Python origin and
  scope; only unfinished seeds are resolved. PubMed's related results can
  change, so preserve the completed plan rather than re-resolving later.
- `plan.json` records manifest hashes, neighbor lists and shortfalls, held-out
  golds encountered as neighbors, counts, and the final sorted list and its
  SHA-256. `import` and `verify` rebuild and check the plan against the current
  manifests and recorded links. PMID list hashes use lexicographically sorted
  ASCII PMIDs, one per line with a final newline for a nonempty list.
- `import.json` binds the plan file's SHA-256 to the local stack. It journals
  requested IDs and hashes, Rust job IDs, and terminal job counts. The CLI
  logs in with Rust's admin session and sends explicit IDs with
  `similar_per_pmid: 0`; Rust owns all document writes. After a polling error
  or timeout, rerun `import` with the same arguments to poll the recorded
  job, not post it again. `--wait-seconds` controls the polling deadline.
  After a clean partial import or interruption, it can submit only still
  missing frozen IDs. If the POST receipt is missing, do not guess or resend:
  discard the disposable stack and start with fresh stores and a new artifact
  directory. Copy the unchanged `plan.json` into that directory to keep the
  frozen list. Retain the old artifacts for diagnosis.
- `verification.json` compares the entire Qdrant collection (all pages) with
  an unfiltered read of MySQL `documents`. A PMID counts only when an indexed,
  non-deleting PubMed row has actual points for its UUID. The report records
  expected and actual list hashes, a UUID-to-PMID and point-count map hash,
  counts, missing IDs and discrepancies. Extra or held-out rows, orphan
  points, and inconsistent index status block verification. A completed job's
  counters must also agree with the observed membership of its requested IDs.

Before starting or resuming experiments, require a fresh `verify` exit 0 and
`verification.json` with `verified: true` and `scope: "pubmedqa"` for that
stack and plan. A previous report is not evidence if the current command
fails or the stores change. Record the plan and verified membership hashes
with the run configuration. Investigate discrepancies using the report, the
journal, and service logs; if necessary rebuild on fresh disposable stores
from the same frozen plan. Do not edit the plan to hide missing IDs, bypass
held-out exclusions, or repair MySQL manually. Verification proves document
membership, not the contents or ranking quality of individual chunks.
