import csv
import json
from collections import Counter, defaultdict
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory

from answer_runner.evidence import export_sheet
from inference import LABELS, bootstrap, finding_scores

SEED = 101
DRAWS = 5000
FINDINGS = 99
ANSWERS = 50
HUMAN_FINDINGS = 20
HUMAN_ANSWERS = 10
SETS = 9
SET_SIZE = 11


class ReportInputError(ValueError):
    pass


def unique_keys(pairs):
    row = dict(pairs)
    if len(row) != len(pairs):
        raise ValueError("duplicate JSON member")
    return row


def load_json(path, name):
    try:
        return json.loads(path.read_bytes(), object_pairs_hook=unique_keys)
    except (OSError, ValueError):
        raise ReportInputError(f"cannot read {name} as JSON") from None


def sheet_rows(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.reader(stream, strict=True))


def frozen_sample(questions, rag, sample_seed, human_path):
    with TemporaryDirectory() as tmp:
        path = Path(tmp) / "sample.csv"
        sampled = export_sheet(path, questions, rag, sample_seed)
        header, *expected = sheet_rows(path)
    if (sampled != ANSWERS or len(expected) != FINDINGS
            or len({row[0] for row in expected}) != ANSWERS):
        raise ReportInputError("replayed sample must contain 99 findings from 50 answers")
    try:
        human = sheet_rows(human_path)
    except (OSError, UnicodeError, csv.Error):
        raise ReportInputError("cannot read the human CSV") from None
    if (len(human) != FINDINGS + 1 or human[0] != header
            or any(row[:-1] != ref[:-1] for row, ref in zip(human[1:], expected))):
        raise ReportInputError("human CSV does not match the frozen IDs, row order and sample content")
    labels = [row[-1] for row in human[1:]]
    if any(label not in (*LABELS, "") for label in labels):
        raise ReportInputError("invalid human label vocabulary")
    reviewed = {row[0] for row in expected[:HUMAN_FINDINGS]}
    if (labels != ["supported"] * HUMAN_FINDINGS + [""] * (FINDINGS - HUMAN_FINDINGS)
            or len(reviewed) != HUMAN_ANSWERS
            or reviewed.intersection(row[0] for row in expected[HUMAN_FINDINGS:])):
        raise ReportInputError("expected the original 20 human ratings from the first 10 answers and 79 blanks")
    return expected, labels


def indexed_rows(rows, ids, fields, name):
    if not isinstance(rows, list):
        raise ReportInputError(f"{name}: expected an array")
    indexed = {}
    for row in rows:
        if not isinstance(row, dict) or row.keys() != fields or type(row["id"]) is not int:
            raise ReportInputError(f"{name}: invalid row shape or ID type")
        item_id = row["id"]
        if item_id not in ids:
            raise ReportInputError(f"{name}: unexpected ID")
        if item_id in indexed:
            raise ReportInputError(f"{name}: duplicate ID")
        indexed[item_id] = row
    if indexed.keys() != ids:
        raise ReportInputError(f"{name}: missing IDs")
    return indexed


def aligned_ai_labels(sample, order_path, blind_dir):
    order = load_json(order_path, "shuffle order")
    expected = list(range(FINDINGS))
    Random(SEED).shuffle(expected)
    if not isinstance(order, list) or any(type(offset) is not int for offset in order) or order != expected:
        raise ReportInputError("shuffle order does not match the seeded zero-based permutation")
    for number in range(1, SETS + 1):
        name = f"AI set {number}"
        end = number * SET_SIZE + 1
        rows = indexed_rows(load_json(blind_dir / f"set{number}.json", name),
                            set(range(end - SET_SIZE, end)), {"id", "claim", "passages"}, name)
        for item_id, row in rows.items():
            ref = sample[order[item_id - 1]]
            passages = [item["chunk"]["text"] for item in json.loads(ref[5])]
            if (row["claim"], row["passages"]) != (ref[4], passages):
                raise ReportInputError(f"{name}: claim or cited passages do not match the frozen sample")

    name = "AI decisions"
    decisions = indexed_rows(load_json(blind_dir / "decisions.json", name), set(range(1, FINDINGS + 1)),
                             {"id", "label", "reason"}, name)
    aligned = [""] * FINDINGS
    for item_id, row in decisions.items():
        if row["label"] not in LABELS:
            raise ReportInputError("invalid AI label vocabulary")
        if not isinstance(row["reason"], str):
            raise ReportInputError("AI decisions: invalid rationale field")
        aligned[order[item_id - 1]] = row["label"]
    return aligned


def citation_scores(sample, human, ai):
    clusters = defaultdict(list)
    for row, label in zip(sample, ai, strict=True):
        clusters[row[0]].append(label)
    human_counts = Counter(label for label in human if label)
    return {
        "ai_counts": Counter(ai),
        "ai_metrics": bootstrap(clusters, {"ai": clusters}, finding_scores, SEED, DRAWS)["ai"],
        "human_counts": human_counts,
        "overlap": human_counts.total(),
        "agreements": sum(bool(h) and h == a for h, a in zip(human, ai, strict=True)),
    }
