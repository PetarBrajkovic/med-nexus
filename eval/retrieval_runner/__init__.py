import json
import re
from hashlib import sha256
from math import isfinite
from pathlib import Path
from uuid import UUID

from dataset import ManifestRow
from retrieval_metrics import CUTOFFS, UnmappedDocumentError, score_retrieval
from run_storage import RunStorage, iter_results

TOP_K = 50
DOCUMENT_TARGET = max(CUTOFFS)
MODES = ("dense", "sparse", "hybrid")
MODELS = "BAAI/bge-small-en-v1.5 + Qdrant/bm25 + BAAI/bge-reranker-base"
PMID = re.compile(r"[1-9][0-9]*")


def read_manifest(path: Path) -> tuple[list[ManifestRow], str]:
    raw = path.read_bytes()
    questions = []
    seen = set()
    for number, line in enumerate(raw.splitlines(), start=1):
        row = json.loads(line)
        if not isinstance(row, dict) or not (
            isinstance(row.get("question_id"), str) and row["question_id"].strip()
            and isinstance(row.get("question"), str) and row["question"].strip()
            and isinstance(row.get("gold_pmid"), str) and PMID.fullmatch(row["gold_pmid"])
            and row.get("decision") in ("yes", "no", "maybe")
            and type(row.get("held_out")) is bool
        ):
            raise ValueError(f"{path}:{number}: invalid E01 manifest row")
        if row["question_id"] in seen:
            raise ValueError(f"{path}:{number}: duplicate question_id")
        seen.add(row["question_id"])
        questions.append(row)
    if not questions:
        raise ValueError(f"{path}: empty manifest")
    return questions, sha256(raw).hexdigest()


def document_ids(response: dict) -> list[str]:
    if not isinstance(response, dict) or not isinstance(response.get("chunks"), list):
        raise ValueError("/search must return an object with a chunks array")
    if len(response["chunks"]) > TOP_K:
        raise ValueError(f"/search returned more than {TOP_K} chunks")
    ids = []
    for chunk in response["chunks"]:
        if not isinstance(chunk, dict):
            raise ValueError("/search returned a non-object chunk")
        document_id = chunk.get("document_id")
        if not isinstance(document_id, str) or str(UUID(document_id)) != document_id:
            raise ValueError("/search returned a noncanonical document UUID")
        score = chunk.get("score")
        if type(score) not in (float, int) or not isfinite(score):
            raise ValueError("/search returned a missing or non-finite chunk score")
        ids.append(document_id)
    return ids


def unique_pmids(question_id: str, ids: list[str], mapping: dict) -> set[str]:
    if not isinstance(mapping, dict):
        raise ValueError(f"Question {question_id!r}: expected a UUID-to-PMID mapping")
    pmids = set()
    for document_id in ids:
        pmid = mapping.get(document_id)
        if pmid is None:
            raise UnmappedDocumentError(question_id, document_id)
        if not isinstance(pmid, str) or not PMID.fullmatch(pmid):
            raise ValueError(f"Question {question_id!r}: invalid PMID for {document_id}")
        pmids.add(pmid)
    if set(mapping) != set(ids):
        raise ValueError(f"Question {question_id!r}: mapping contains UUIDs outside the response")
    return pmids


def run_sweep(runs_dir: Path, run_id: str, questions: list[ManifestRow], config: dict,
              search, resolve_pmids) -> dict:
    by_id = {question["question_id"]: question for question in questions}
    if not questions or len(by_id) != len(questions):
        raise ValueError("the sweep needs a nonempty question set with unique IDs")
    selection = sha256(json.dumps(questions, sort_keys=True).encode("utf-8")).hexdigest()
    arms = []
    for mode in MODES:
        for rerank in (False, True):
            request_flags = {"top_k": TOP_K, "retrieval": mode, "rerank": rerank}
            arm_config = {**config, "flags": {
                **config["flags"], **request_flags, "selection_sha256": selection,
                "document_target": DOCUMENT_TARGET,
            }}
            name = f"{run_id}-{mode}-{'on' if rerank else 'off'}"
            arm = RunStorage(runs_dir, name, arm_config)
            arms.append((name, arm, request_flags))

    metrics_by_arm = {}
    pmid_by_document_id = {}
    for name, arm, request_flags in arms:
        joined = {}
        shortfalls = {}

        def record(question_id: str, ids: list[str], mapping: dict) -> tuple[int, int]:
            count = len(unique_pmids(question_id, ids, mapping))
            shortfall = max(0, DOCUMENT_TARGET - count)
            for document_id, pmid in mapping.items():
                if pmid_by_document_id.setdefault(document_id, pmid) != pmid:
                    raise ValueError(f"UUID {document_id}: PMID changed across retrieval results")
            if shortfall:
                shortfalls[question_id] = shortfall
            joined[question_id] = {"chunks": [{"document_id": doc_id} for doc_id in ids]}
            return count, shortfall

        for row in iter_results(arm.path):
            question_id = row["question_id"]
            if question_id not in by_id:
                raise ValueError(f"{name}: results contain a question outside the sweep")
            count, shortfall = record(question_id, document_ids(row["response"]),
                                      row.get("pmid_by_document_id"))
            if row.get("unique_document_count") != count or row.get("document_shortfall") != shortfall:
                raise ValueError(f"Question {question_id!r}: saved shortfall does not match response")

        for question_id, question in by_id.items():
            if arm.is_completed(question_id):
                continue
            try:
                response = search({"query": question["question"], **request_flags})
                ids = document_ids(response)
                mapping = resolve_pmids(list(dict.fromkeys(ids))) if ids else {}
                count, shortfall = record(question_id, ids, mapping)
                row = {
                    "question_id": question_id,
                    "response": response,
                    "pmid_by_document_id": mapping,
                    "unique_document_count": count,
                    "document_shortfall": shortfall,
                }
                arm.append_result(row)
            except (ValueError, OSError, RuntimeError) as exc:
                raise RuntimeError(f"{name}, question {question_id!r}: {exc}") from None

        metrics = score_retrieval(
            ((question, joined[question_id]) for question_id, question in by_id.items()),
            pmid_by_document_id,
        )
        snapshot = {**metrics, "document_shortfalls": shortfalls}
        arm.write_metrics(snapshot)
        metrics_by_arm[name] = snapshot
    return metrics_by_arm
