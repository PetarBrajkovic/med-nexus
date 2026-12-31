# Freeze the PubMedQA manifests

Use Python 3.12+ and run the commands from `eval/`. The only input is the original
1,000-record PubMedQA labeled set (PQA-L), `data/ori_pqal.json` in the upstream
repository. It is a JSON object keyed by PMID. Each value supplies `QUESTION`
and `final_decision`; contexts and long answers are not copied to manifests.

- **Version:** upstream commit `1cbae8e92f72f20c8d3747cbb3bf5bc53554d997`.
- **License:** the upstream repository carries an [MIT license][license]. This
  is not a separate license determination for third-party PubMed content.
  Keep downloads and generated manifests local under Git-ignored `eval/data/`.
- **Source SHA-256:** `8b3276be8942ebbd77f3ddcda12c1749bf0e490045a736fd8438ee40cf37a41d`.
- **Split seed:** `94`.

[license]: https://github.com/pubmedqa/pubmedqa/blob/1cbae8e92f72f20c8d3747cbb3bf5bc53554d997/LICENSE

Download the exact bytes once (Bash):

```bash
mkdir -p data
revision=1cbae8e92f72f20c8d3747cbb3bf5bc53554d997
base=https://raw.githubusercontent.com/pubmedqa/pubmedqa
curl -fL "$base/$revision/data/ori_pqal.json" -o data/ori_pqal.json
```

Generate the manifests offline, with no services or dependencies to install:

```bash
python -m dataset data/ori_pqal.json data/pqal
```

The command checks the checksum before writing and rejects an existing output
directory. To reproduce into a fresh directory, rerun with `data/pqal-repeat`
as the output; the three files should match byte for byte. If a write fails,
use a fresh directory rather than using partial output.

## Outputs

`tune.jsonl` and `report.jsonl` each contain 500 rows in string `question_id`
order. The five required fields are:

| Field | Type | Meaning |
|---|---|---|
| `question_id` | string | Stable ID for joining results; equals the upstream PMID. |
| `question` | string | Original non-blank `QUESTION` text. |
| `gold_pmid` | string | Gold document's canonical PMID (positive ASCII decimal, no leading zeros). |
| `decision` | string | Original `final_decision`: `yes`, `no`, or `maybe`. |
| `held_out` | boolean | If true, exclude this gold document from the evaluation corpus. |

Illustrative row (not benchmark data):

```json
{"question_id":"123","question":"Example?","gold_pmid":"123","decision":"yes","held_out":false}
```

`metadata.json` records the upstream version, URL, license, source checksum,
seed and counts. The split ranks PMIDs by the SHA-256 digest of ASCII
`<seed>:<PMID>` (PMID string breaks ties). The first 500 go to tune; the next
500 go to report. The first 100 in each ranked half are marked held out before
sorting the output rows by question ID. Membership does not depend on input
key order or Python's shuffle implementation. This is a MedNexus-specific,
non-stratified split, not the upstream PubMedQA split.

Use tune only to calibrate abstention; report only frozen-setting results.
The corpus builder must subtract the union of the 200 held-out gold PMIDs
from its final import list **after** adding distractors, even if one of those
PMIDs was suggested as a neighbor. Held-out rows are not scored for retrieval
Recall@k or MRR. The manifests do not create or verify an indexed corpus.

Dataset tests run offline without a copy of PubMedQA:

```bash
python -m unittest discover -s tests -p test_dataset.py
```
