import argparse
import csv
import json
import sys
from collections import defaultdict
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from answer_runner.evidence import export_sheet
from answer_runner.runner import replay_pair
from inference import ACCURACY, LABELS, answer_scores, bootstrap, compare, finding_scores, retrieval_scores
from retrieval_metrics import CUTOFFS, score_retrieval
from retrieval_runner import DOCUMENT_TARGET, MODES, TOP_K, document_ids, unique_pmids
from run_storage import iter_results


def retrieval_rows(runs, questions, protocol):
    selection = sha256(json.dumps(list(questions.values()), sort_keys=True).encode()).hexdigest()
    flags = protocol["flags"]
    arms = {}
    pmids = {}
    for mode in MODES:
        for rerank in (False, True):
            name = f"report-{mode}-{'on' if rerank else 'off'}"
            path = runs / name
            expected = {**protocol, "split": "report", "seeds": {"split": protocol["seeds"]["split"]},
                        "flags": {**flags, "manifest_sha256": flags["manifest_sha256"]["report"],
                                  "selection_sha256": selection, "document_target": DOCUMENT_TARGET,
                                  "top_k": TOP_K, "retrieval": mode, "rerank": rerank}}
            if json.loads((path / "config.json").read_bytes()) != expected:
                raise ValueError(f"{name}: configuration does not match freeze")
            joined = []
            for row in iter_results(path):
                qid = row["question_id"]
                if qid not in questions:
                    raise ValueError(f"{name}: unknown question_id")
                response = row["response"]
                mapping = row["pmid_by_document_id"]
                unique_pmids(qid, document_ids(response), mapping)
                for doc, pmid in mapping.items():
                    if pmids.setdefault(doc, pmid) != pmid:
                        raise ValueError(f"{name}: inconsistent document mapping")
                joined.append((questions[qid], response))
            arms[name] = score_retrieval(joined, pmids)["per_question"]
    return arms


def sheet_rows(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.reader(stream, strict=True))


def faithfulness(questions, rag, sample_seed, labels, seed, draws):
    with TemporaryDirectory() as tmp:
        sheet = Path(tmp) / "sample.csv"
        sampled = export_sheet(sheet, questions, rag, sample_seed)
        expected = sheet_rows(sheet)
    rows = sheet_rows(labels) if labels else expected
    if (not rows or rows[0] != expected[0] or len(rows) != len(expected)
            or any(row[:-1] != ref[:-1] for row, ref in zip(rows[1:], expected[1:]))):
        raise ValueError("preserve the sampled rows, order and all columns except label")
    groups = defaultdict(list)
    labeled = 0
    for row in rows[1:]:
        label = row[-1]
        if label and label not in LABELS:
            raise ValueError("expected supported, partial, unsupported or blank")
        labeled += bool(label)
        groups[row[0]].append(label)
    result = {"sampled_answers": sampled, "answers_with_findings": len(groups),
              "findings": len(rows) - 1, "labeled": labeled, "metrics": None}
    if labeled and labeled == result["findings"]:
        result["metrics"] = bootstrap(groups, {"rag": groups}, finding_scores, seed, draws)["rag"]
    return result


def report(inputs, runs, labels, seed, draws):
    frozen = json.loads((runs / "frozen.json").read_bytes())
    protocol = frozen["protocol"]
    flags = protocol["flags"]
    amendment = runs / "amendment.json"
    revision = None
    pair = runs / "report-answers"
    if amendment.exists() or (runs / "report-answers-v2").exists():
        record = json.loads(amendment.read_bytes())
        revision = record["rag_revision"]
        if not revision or record["no_rag_revision"] != protocol["revision"]:
            raise ValueError("amendment does not match freeze")
        pair = runs / "report-answers-v2"
    summary, questions, responses, config = replay_pair(inputs, pair, rag_revision=revision)
    saved = config["flags"]
    if (config["split"] != "report" or config["revision"] != protocol["revision"]
            or config["seeds"] != protocol["seeds"] or config["model"] != flags["answers"]["model"]
            or saved["manifest_sha256"] != flags["manifest_sha256"]["report"]
            or saved["answer_score_cutoff"] != frozen["calibration"]["cutoff"]
            or any(saved[key] != flags["answers"][key] for key in ("top_k", "temperature", "timeout_seconds"))
            or any(saved[key] != flags[key] for key in ("target", "document_map_sha256", "plan_sha256",
                                                        "actual_pmids_sha256", "expected_pmids_sha256", "corpus_scope"))):
        raise ValueError("answer pair does not match freeze")
    answers = {arm: {q: (questions[q], row) for q, row in rows.items()} for arm, rows in responses.items()}
    correct = {arm: {q: question["decision"] == row["decision"] for q, (question, row) in rows.items()}
               for arm, rows in answers.items()}
    retained = {q for q, question in questions.items() if not question["held_out"]}
    retrieval = retrieval_rows(runs, questions, protocol)
    hits = {f"recall_at_{k}": {arm: {q: row["recall_at"][str(k)] for q, row in rows.items()}
                               for arm, rows in retrieval.items()} for k in CUTOFFS}
    findings = faithfulness(questions, responses["rag"], config["seeds"]["label_sample"], labels, seed, draws)
    return {
        "bootstrap": {"seed": seed, "draws": draws, "method": "percentile 95%, inclusive linear"},
        "manifest_sha256": saved["manifest_sha256"],
        "service_revisions": {"rag": revision or config["revision"], "no-rag": config["revision"]},
        "questions": summary["question_count"], "held_out": len(questions) - len(retained),
        "answers": bootstrap(questions, answers, answer_scores, seed, draws),
        "retrieval": bootstrap(retained, retrieval, retrieval_scores, seed, draws),
        "faithfulness": findings,
        "mcnemar": compare(questions, {ACCURACY: correct}) + compare(retained, hits),
    }


def main():
    parser = argparse.ArgumentParser(description="Offline E07 report statistics (JSON to stdout)")
    parser.add_argument("inputs", type=Path, help="E01 manifest directory")
    parser.add_argument("runs", type=Path, help="E07 frozen run directory")
    parser.add_argument("--labels", type=Path, help="human-labeled copy of the exported CSV")
    parser.add_argument("--seed", type=int, default=101)
    parser.add_argument("--draws", type=int, default=5000)
    args = parser.parse_args()
    try:
        result = report(**vars(args))
        print(json.dumps(result, sort_keys=True, indent=2, allow_nan=False))
    except (ValueError, OSError, KeyError, RuntimeError, csv.Error) as exc:
        parser.exit(1, f"statistics: {exc}\n")


if __name__ == "__main__":
    main()
