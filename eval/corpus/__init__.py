import json
import os
import re
from hashlib import sha256
from pathlib import Path

from dataset import HELD_OUT_PER_SPLIT, SPLIT_SIZE

NEIGHBORS = 10


def json_bytes(data) -> bytes:
    return (json.dumps(data, sort_keys=True, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def digest(data: bytes) -> str:
    return sha256(data).hexdigest()


def pmid_hash(pmids: list[str]) -> str:
    return digest("".join(pmid + "\n" for pmid in pmids).encode("ascii"))


def write_json(path: Path, data) -> None:
    temporary = path.with_suffix(".json.tmp")
    with temporary.open("wb") as stream:
        stream.write(json_bytes(data))
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(path)


def valid_pmid(value) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[1-9][0-9]*", value) is not None


def read_manifests(directory: Path, smoke: bool) -> dict:
    seeds = set()
    excluded = set()
    hashes = {}
    for split in ("tune", "report"):
        raw = (directory / f"{split}.jsonl").read_bytes()
        hashes[split] = digest(raw)
        held = rows = 0
        for line in raw.decode("utf-8").splitlines():
            row = json.loads(line)
            if not isinstance(row, dict):
                raise ValueError(f"{split}: expected a manifest row")
            pmid = row.get("gold_pmid")
            if (not valid_pmid(pmid) or row.get("question_id") != pmid
                    or pmid in seeds or type(row.get("held_out")) is not bool):
                raise ValueError(f"{split}: invalid or duplicate gold PMID / held-out flag")
            seeds.add(pmid)
            rows += 1
            if row["held_out"]:
                excluded.add(pmid)
                held += 1
        if smoke:
            if not 0 < held < rows:
                raise ValueError(f"{split}: smoke requires held-out and retained golds")
        elif (rows, held) != (SPLIT_SIZE, HELD_OUT_PER_SPLIT):
            raise ValueError(f"{split}: expected {SPLIT_SIZE} rows with {HELD_OUT_PER_SPLIT} held out")
    return {"manifest_sha256": hashes, "scope": "smoke" if smoke else "pubmedqa",
            "seeds": sorted(seeds), "excluded_pmids": sorted(excluded)}


def validate_neighbors(seed: str, neighbors) -> None:
    if (not isinstance(neighbors, list) or len(neighbors) > NEIGHBORS
            or not all(map(valid_pmid, neighbors)) or len(set(neighbors)) != len(neighbors)
            or seed in neighbors):
        raise ValueError(f"invalid neighbor response for seed {seed}")


def build_plan(inputs: dict, neighbors: dict) -> dict:
    seeds = set(inputs["seeds"])
    if set(neighbors) != seeds:
        raise ValueError("neighbor evidence must cover every seed, including held-out seeds")
    expanded = set(seeds)
    linked_golds = set()
    shortfalls = {}
    for seed, links in neighbors.items():
        validate_neighbors(seed, links)
        expanded.update(links)
        linked_golds.update(seeds.intersection(links))
        if len(links) < NEIGHBORS:
            shortfalls[seed] = len(links)
    excluded = set(inputs["excluded_pmids"])
    final = sorted(expanded - excluded)
    return inputs | {
        "format": 1,
        "similar_per_seed": NEIGHBORS,
        "neighbors": neighbors,
        "neighbor_shortfalls": shortfalls,
        "held_out_returned_as_neighbors": sorted(linked_golds & excluded),
        "final_pmids": final,
        "final_pmids_sha256": pmid_hash(final),
        "counts": {"seeds": len(seeds), "excluded_golds": len(excluded),
                   "expanded_unique": len(expanded), "distractors": len(expanded - seeds),
                   "final": len(final)},
    }


def load_plan(manifests: Path, corpus: Path, smoke: bool) -> tuple[dict, str]:
    inputs = read_manifests(manifests, smoke)
    raw = (corpus / "plan.json").read_bytes()
    stored = json.loads(raw)
    if not isinstance(stored, dict) or not isinstance(stored.get("neighbors"), dict):
        raise ValueError("invalid frozen plan")
    expected = build_plan(inputs, stored["neighbors"])
    if raw != json_bytes(expected):
        raise ValueError("frozen plan disagrees with its neighbor evidence or manifests")
    return expected, digest(raw)


def freeze(manifests: Path, corpus: Path, smoke: bool, python_origin: str, resolve) -> dict:
    inputs = read_manifests(manifests, smoke)
    corpus.mkdir(parents=True, exist_ok=True)
    if (corpus / "plan.json").exists():
        raise ValueError("corpus is already frozen; reuse the plan or choose a new directory")
    path = corpus / "neighbors.json"
    config = inputs | {"python_origin": python_origin, "similar_per_seed": NEIGHBORS}
    neighbors = {}
    if path.exists():
        checkpoint = json.loads(path.read_bytes())
        if not isinstance(checkpoint, dict) or checkpoint.get("config") != config:
            raise ValueError("neighbor checkpoint does not match inputs; use a new directory")
        neighbors = checkpoint.get("neighbors")
        if not isinstance(neighbors, dict) or set(neighbors) - set(inputs["seeds"]):
            raise ValueError("invalid neighbor checkpoint")
        for seed, links in neighbors.items():
            validate_neighbors(seed, links)
    for seed in inputs["seeds"]:
        if seed not in neighbors:
            links = resolve(seed)
            validate_neighbors(seed, links)
            neighbors[seed] = links
            write_json(path, {"config": config, "neighbors": neighbors})
    plan = build_plan(inputs, neighbors)
    write_json(corpus / "plan.json", plan)
    return plan


def compare_membership(plan: dict, rows: dict, point_counts: dict) -> dict:
    expected = set(plan["final_pmids"])
    excluded = set(plan["excluded_pmids"])
    pubmed = {doc: row["pmid"] for doc, row in rows.items() if row["source"] == "pubmed"}
    row_pmids = set(pubmed.values())
    indexed = {doc for doc in pubmed if rows[doc]["status"] == "indexed" and not rows[doc]["deleting"]}
    actual = sorted(pubmed[doc] for doc in indexed & point_counts.keys())
    problems = {
        "held_out_pmids": sorted(excluded & row_pmids),
        "unexpected_pmids": sorted(row_pmids - expected),
        "non_pubmed_documents": sorted(rows.keys() - pubmed.keys()),
        "deleting_documents": sorted(doc for doc, row in rows.items() if row["deleting"]),
        "orphan_point_documents": sorted(point_counts.keys() - rows.keys()),
        "points_without_indexed_status": sorted((point_counts.keys() & rows.keys()) - indexed),
        "indexed_without_points": sorted(pubmed[doc] for doc in indexed - point_counts.keys()),
    }
    missing = sorted(expected - set(actual))
    return {
        "verified": not any(problems.values()) and not missing,
        "counts": {"expected": len(expected), "mysql_documents": len(rows),
                   "qdrant_documents": len(point_counts), "qdrant_points": sum(point_counts.values()),
                   "actual": len(actual), "missing": len(missing)},
        "expected_pmids_sha256": plan["final_pmids_sha256"],
        "actual_pmids_sha256": pmid_hash(actual),
        "document_map_sha256": digest(json_bytes({doc: [pubmed[doc], point_counts[doc]]
                                                  for doc in indexed & point_counts.keys()})),
        "actual_pmids": actual,
        "missing_pmids": missing,
        "missing_mysql_rows": sorted(expected - row_pmids),
        "not_indexed": {pubmed[doc]: rows[doc]["status"] for doc in sorted(pubmed.keys() - indexed)},
        "problems": problems,
    }
