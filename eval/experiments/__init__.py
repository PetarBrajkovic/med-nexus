import json
import math
from pathlib import Path
from time import monotonic

from corpus import digest, write_json
from retrieval_runner import MODELS, MODES, TOP_K, document_ids, read_manifest
from retrieval_runner.__main__ import verified_corpus
from retrieval_runner.clients import SEARCH_ATTEMPTS, SEARCH_TIMEOUT
from run_storage import RunStorage, iter_results

SEARCH = {"retrieval": "hybrid", "rerank": True, "top_k": 8}
MODEL = "medgemma2:e4b-q4_K_M"


def select_cutoff(scores: dict, held: set) -> dict:
    if not held or not held < scores.keys():
        raise ValueError("need both held-out and retained tune questions")
    values = {score for score in scores.values() if score is not None}
    if not values or not all(map(math.isfinite, values)):
        raise ValueError("need finite tune scores")
    upper = math.nextafter(max(values), math.inf)
    if math.isfinite(upper):
        values.add(upper)
    best = None
    for cutoff in sorted(values):
        abstain = {qid for qid, score in scores.items() if score is None or score < cutoff}
        tp = len(held & abstain)
        f1 = 2 * tp / (len(held) + len(abstain))
        if best is None or f1 > best["f1"]:
            best = {"cutoff": cutoff, "f1": f1, "true_abstentions": tp,
                    "abstentions": len(abstain), "held_out": len(held), "count": len(scores)}
    return best


def top_score(response):
    ids = document_ids(response)
    if len(ids) > SEARCH["top_k"]:
        raise ValueError("too many tune hits")
    return response["chunks"][0]["score"] if ids else None


def protocol(inputs: Path, corpus: Path, revision: str, model_digest: str) -> dict:
    plan, evidence = verified_corpus(inputs, corpus, False)
    metadata = json.loads((inputs / "metadata.json").read_bytes())
    if metadata["seed"] != 94:
        raise ValueError("unexpected E01 seed")
    return {
        "revision": revision, "model": MODELS, "split": "tune",
        "seeds": {"split": 94, "generation": 42, "label_sample": 99},
        "flags": {**evidence, "manifest_sha256": plan["manifest_sha256"],
                  "objective": "maximize held-out F1 for empty or first score < cutoff",
                  "candidates": "unique tune scores plus next float above maximum",
                  "tie_break": "lowest cutoff", "search": SEARCH, "report_split": "report",
                  "search_timeout_seconds": SEARCH_TIMEOUT, "search_attempts": SEARCH_ATTEMPTS,
                  "retrieval": {"modes": list(MODES), "rerank": [False, True], "top_k": TOP_K},
                  "answers": {"model": MODEL, "digest": model_digest, "temperature": 0,
                              "decision": True, "use_retrieval": [True, False],
                              "timeout_seconds": 180, "top_k": SEARCH["top_k"]}},
    }


def freeze(inputs: Path, runs: Path, config: dict, search=None) -> dict:
    questions, sha = read_manifest(inputs / "tune.jsonl")
    if sha != config["flags"]["manifest_sha256"]["tune"]:
        raise ValueError("tune manifest changed")
    path = runs / "frozen.json"
    if not path.exists() and (search is None or any(runs.glob("report*"))):
        raise ValueError("need a freeze before report access")
    tune = runs / "tune"
    if path.exists() and json.loads((tune / "config.json").read_bytes()) != config:
        raise ValueError("tune protocol changed")
    if not path.exists():
        store = RunStorage(runs, "tune", config)
        for question in questions:
            qid = question["question_id"]
            if not store.is_completed(qid):
                start = monotonic()
                response = search({"query": question["question"], **SEARCH})
                top_score(response)
                store.append_result({"question_id": qid, "response": response,
                                     "elapsed_seconds": monotonic() - start})
    scores = {row["question_id"]: top_score(row["response"]) for row in iter_results(tune)}
    if scores.keys() != {q["question_id"] for q in questions}:
        raise ValueError("tune coverage mismatch")
    metrics = select_cutoff(scores, {q["question_id"] for q in questions if q["held_out"]})
    frozen = {"protocol": config, "calibration": metrics,
              "results_sha256": digest((tune / "results.jsonl").read_bytes())}
    if path.exists():
        if json.loads(path.read_bytes()) != frozen:
            raise ValueError("frozen experiment changed")
    else:
        store.write_metrics(metrics)
        write_json(path, frozen)
    return metrics
