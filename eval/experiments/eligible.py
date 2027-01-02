import argparse
import json
import os
from pathlib import Path

from corpus import (build_plan, compare_membership, digest, json_bytes, load_plan,
                    read_manifests, write_json)
from corpus.live import Service, isolated_target, mysql_documents, qdrant_documents

UNAVAILABLE = "38064889"


def eligible_plan(inputs, original):
    if UNAVAILABLE in inputs["seeds"] or UNAVAILABLE not in original["final_pmids"]:
        raise ValueError("the unavailable PMID must be a distractor")
    links = {seed: [p for p in neighbors if p != UNAVAILABLE]
             for seed, neighbors in original["neighbors"].items()}
    return build_plan(inputs, links)


def verify(inputs, source, destination):
    original, original_sha = load_plan(inputs, source, False)
    journal = json.loads((source / "import.json").read_bytes())
    target = isolated_target(**journal["binding"]["target"])
    if (journal["binding"]["plan_sha256"] != original_sha or not journal["jobs"]
            or any(job["outcome"]["status"] != "completed" for job in journal["jobs"])):
        raise ValueError("expected completed original import")
    plan = eligible_plan(read_manifests(inputs, False), original)
    destination.mkdir(parents=True, exist_ok=True)
    path = destination / "plan.json"
    if path.exists() and path.read_bytes() != json_bytes(plan):
        raise ValueError("choose a separate directory for the eligible corpus")
    report = destination / "verification.json"
    report.unlink(missing_ok=True)
    rows = mysql_documents(target, os.environ["EVAL_MYSQL_USER"], os.environ["EVAL_MYSQL_PASSWORD"])
    points = qdrant_documents(Service(target["qdrant"]), target["collection"])
    before = compare_membership(original, rows, points)
    if before["missing_pmids"] != [UNAVAILABLE] or any(before["problems"].values()):
        raise ValueError("expected only the declared unavailable distractor")
    result = compare_membership(plan, rows, points)
    if not result["verified"]:
        raise ValueError("eligible corpus verification failed")
    write_json(path, plan)
    write_json(report, {"format": 1, "scope": "pubmedqa", "target": target,
                        "plan_sha256": digest(path.read_bytes()), "source_plan_sha256": original_sha,
                        "unavailable_distractor": UNAVAILABLE, **result})
    print("Verified eligible corpus:", result["counts"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("inputs", type=Path)
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--isolated", required=True, action="store_true")
    args = parser.parse_args()
    verify(args.inputs, args.source, args.destination)
