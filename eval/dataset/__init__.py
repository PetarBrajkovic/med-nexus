import json
import re
from hashlib import sha256
from typing import TypedDict


VERSION = "1cbae8e92f72f20c8d3747cbb3bf5bc53554d997"
SOURCE_URL = (
    f"https://raw.githubusercontent.com/pubmedqa/pubmedqa/{VERSION}/data/ori_pqal.json"
)
SOURCE_SHA256 = "8b3276be8942ebbd77f3ddcda12c1749bf0e490045a736fd8438ee40cf37a41d"
LICENSE_URL = f"https://github.com/pubmedqa/pubmedqa/blob/{VERSION}/LICENSE"
SEED = 94
SPLIT_SIZE = 500
HELD_OUT_PER_SPLIT = 100


class ManifestRow(TypedDict):
    question_id: str
    question: str
    gold_pmid: str
    decision: str
    held_out: bool


def _unique_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    obj: dict[str, object] = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(f"duplicate JSON key: {key!r}")
        obj[key] = value
    return obj


def split_pqal(raw: bytes, seed: int = SEED) -> dict[str, list[ManifestRow]]:
    records = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_keys)
    if not isinstance(records, dict):
        raise ValueError("expected a PubMedQA object keyed by PMID")
    if len(records) != 2 * SPLIT_SIZE:
        raise ValueError(f"expected {2 * SPLIT_SIZE} labeled records, got {len(records)}")

    rows: list[ManifestRow] = []
    for pmid, record in records.items():
        if re.fullmatch(r"[1-9][0-9]*", pmid) is None:
            raise ValueError(f"invalid PMID key: {pmid!r}")
        if not isinstance(record, dict):
            raise ValueError(f"PMID {pmid}: expected a record object")
        question = record.get("QUESTION")
        if not isinstance(question, str) or not question.strip():
            raise ValueError(f"PMID {pmid}: QUESTION must be a non-blank string")
        decision = record.get("final_decision")
        if decision not in ("yes", "no", "maybe"):
            raise ValueError(f"PMID {pmid}: final_decision must be yes, no, or maybe")
        rows.append({
            "question_id": pmid,
            "question": question,
            "gold_pmid": pmid,
            "decision": decision,
            "held_out": False,
        })

    rows.sort(key=lambda row: (
        sha256(f"{seed}:{row['gold_pmid']}".encode("ascii")).digest(),
        row["gold_pmid"],
    ))
    splits = {"tune": rows[:SPLIT_SIZE], "report": rows[SPLIT_SIZE:]}
    for split in splits.values():
        for row in split[:HELD_OUT_PER_SPLIT]:
            row["held_out"] = True
        split.sort(key=lambda row: row["question_id"])
    return splits
