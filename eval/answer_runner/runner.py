import json
import re
import sys
from contextlib import closing
from hashlib import sha256
from http.client import HTTPConnection, HTTPException
from math import isfinite
from pathlib import Path
from time import monotonic

from dataset import SEED as SPLIT_SEED, ManifestRow
from retrieval_runner.__main__ import verified_corpus
from run_storage import RunStorage, iter_results

from .evidence import DECISIONS, cited_findings, nonblank
from .metrics import score_arm

ARMS = {"rag": True, "no-rag": False}
GENERATION_SEED = 42
TEMPERATURE = 0


def read_manifest(directory: Path, split: str) -> tuple[dict[str, ManifestRow], str]:
    if split not in ("tune", "report"):
        raise ValueError("split must be tune or report")
    path = directory / f"{split}.jsonl"
    raw = path.read_bytes()
    questions = {}
    for number, line in enumerate(raw.splitlines(), 1):
        row = json.loads(line.decode("utf-8"))
        if (
            not isinstance(row, dict)
            or not all(nonblank(row.get(key)) for key in ("question_id", "question", "gold_pmid"))
            or row.get("decision") not in DECISIONS or type(row.get("held_out")) is not bool
        ):
            raise ValueError(f"{path}:{number}: invalid PubMedQA manifest row")
        qid = row["question_id"]
        if qid in questions:
            raise ValueError(f"{path}:{number}: duplicate question_id {qid!r}")
        questions[qid] = row
    if not questions:
        raise ValueError(f"{path}: empty manifest")
    return questions, sha256(raw).hexdigest()


def pair_path(runs_dir: Path, run_id: str) -> Path:
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", run_id):
        raise ValueError("run_id must use lowercase letters, digits, _ or -")
    return runs_dir / run_id


class RequestError(Exception):
    pass


def request_json(port: int, timeout: float, path: str, payload: dict | None = None) -> dict:
    method = "GET" if payload is None else "POST"
    body = None if payload is None else json.dumps(payload).encode("utf-8")
    headers = {} if payload is None else {"Content-Type": "application/json"}
    try:
        with closing(HTTPConnection("127.0.0.1", port, timeout=timeout)) as connection:
            connection.request(method, path, body=body, headers=headers)
            with connection.getresponse() as response:
                if not 200 <= response.status < 300:
                    message = f"{path}: HTTP {response.status}"
                    if response.status == 503:
                        try:
                            error = json.loads(response.read(1024))
                        except (ValueError, OSError, HTTPException):
                            error = None
                        detail = error.get("detail") if isinstance(error, dict) else None
                        if isinstance(detail, str) and re.fullmatch(r"[a-zA-Z0-9 ._-]{1,120}", detail):
                            message += f": {detail}"
                    raise RequestError(message)
                try:
                    result = json.loads(response.read().decode("utf-8"))
                    json.dumps(result, allow_nan=False)
                except ValueError:
                    raise RequestError(f"{path}: invalid UTF-8 JSON") from None
    except (OSError, HTTPException) as exc:
        raise RequestError(f"{path}: {type(exc).__name__}") from None
    if not isinstance(result, dict):
        raise RequestError(f"{path}: expected a JSON object")
    return result


def read_responses(path: Path, questions: dict[str, ManifestRow], use_retrieval: bool) -> dict:
    responses = {}
    for row in iter_results(path):
        qid = row["question_id"]
        if qid not in questions:
            raise ValueError(f"{path}: unknown question_id {qid!r}")
        try:
            cited_findings(row["response"], use_retrieval)
        except ValueError as exc:
            raise ValueError(f"{path}: question {qid!r}: {exc}") from None
        responses[qid] = row["response"]
    return responses


def summarize(questions: dict[str, ManifestRow], responses: dict[str, dict]) -> dict:
    paired = len(responses["rag"].keys() & responses["no-rag"].keys())
    return {
        "question_count": len(questions),
        "paired_count": paired,
        "missing_pair_count": len(questions) - paired,
        "arms": {arm: score_arm(questions, responses[arm]) for arm in ARMS},
    }


def run_pair(
    manifest_dir: Path, pair_dir: Path, *, split: str, revision: str, model: str,
    corpus_dir: Path, smoke: bool, corpus_id: str, cutoff: float,
    port: int, top_k: int, timeout: float, label_seed: int,
    rag_revision: str | None = None, only_arm: str | None = None,
) -> dict:
    if (rag_revision is None) != (only_arm is None) or (only_arm is not None and only_arm not in ARMS):
        raise ValueError("a revised RAG experiment must run one service revision at a time")
    if not 1 <= port <= 65535 or not 1 <= top_k <= 2**32 - 1:
        raise ValueError("port or top_k out of range")
    if not isfinite(cutoff) or not isfinite(timeout) or timeout <= 0:
        raise ValueError("cutoff must be finite and timeout must be positive and finite")
    if not nonblank(corpus_id):
        raise ValueError("corpus_id must be nonblank")
    plan, corpus_flags = verified_corpus(manifest_dir, corpus_dir, smoke)
    if corpus_flags["target"]["python"] != f"http://127.0.0.1:{port}":
        raise ValueError("Python target does not match E04 verification")
    questions, manifest_digest = read_manifest(manifest_dir, split)
    if manifest_digest != plan["manifest_sha256"][split]:
        raise ValueError("selected manifest does not match the frozen E04 plan")
    flags = {
        **corpus_flags,
        "port": port, "top_k": top_k, "decision": True, "temperature": TEMPERATURE,
        "answer_score_cutoff": cutoff, "timeout_seconds": timeout,
        "corpus_id": corpus_id, "manifest_sha256": manifest_digest,
    }
    config = {
        "split": split, "revision": revision, "model": model,
        "seeds": {"split": SPLIT_SEED, "generation": GENERATION_SEED, "label_sample": label_seed},
    }
    stores = {
        arm: RunStorage(pair_dir, arm, dict(
            config, revision=rag_revision if enabled and rag_revision else revision,
            flags=dict(flags, use_retrieval=enabled),
        ))
        for arm, enabled in ARMS.items()
    }
    responses = {
        arm: read_responses(stores[arm].path, questions, enabled) for arm, enabled in ARMS.items()
    }
    active = ARMS if only_arm is None else {only_arm: ARMS[only_arm]}
    if any(len(responses[arm]) < len(questions) for arm in active):
        health = request_json(port, min(5, timeout), "/health")
        if health.get("ollama_model") != model or health.get("ollama_model_ready") is not True:
            raise RequestError("/health: expected ready Ollama model does not match the service")

    failures = 0
    for qid, question in questions.items():
        for arm, enabled in active.items():
            if stores[arm].is_completed(qid):
                continue
            request = {
                "question": question["question"], "top_k": top_k,
                "decision": True, "use_retrieval": enabled,
            }
            started = monotonic()
            try:
                response = request_json(port, timeout, "/answer", request)
                cited_findings(response, enabled)
            except (RequestError, ValueError) as exc:
                print(f"{arm} {qid!r}: {exc}; will retry on resume", file=sys.stderr)
                failures += 1
                if only_arm and failures >= 3:
                    raise RequestError("three failed requests; inspect the amended arm before resuming") from exc
                continue
            stores[arm].append_result({
                "question_id": qid, "response": response, "elapsed_seconds": monotonic() - started,
            })
            responses[arm][qid] = response

    metrics = summarize(questions, responses)
    for arm, store in stores.items():
        store.write_metrics(metrics["arms"][arm])
    return metrics


def replay_pair(
    manifest_dir: Path, pair_dir: Path, *, rag_revision: str | None = None,
) -> tuple[dict, dict, dict, dict]:
    configs = []
    for arm, enabled in ARMS.items():
        config = json.loads((pair_dir / arm / "config.json").read_bytes())
        if not isinstance(config, dict) or not isinstance(config.get("flags"), dict):
            raise ValueError(f"{arm}: invalid answer run configuration")
        if config["flags"].pop("use_retrieval", None) is not enabled:
            raise ValueError(f"{arm}: unexpected retrieval flag")
        configs.append(config)
    rag, baseline = configs
    expected = baseline if rag_revision is None else dict(baseline, revision=rag_revision)
    if rag != expected or rag["flags"].get("decision") is not True:
        raise ValueError("answer arm configurations do not match")
    map_digest = rag["flags"].get("document_map_sha256")
    if not isinstance(map_digest, str) or not re.fullmatch(r"[a-f0-9]{64}", map_digest):
        raise ValueError("answer pair lacks a recorded E04 document map digest")
    split = rag.get("split")
    questions, manifest_digest = read_manifest(manifest_dir, split)
    if rag["flags"].get("manifest_sha256") != manifest_digest:
        raise ValueError("manifest does not match the recorded SHA-256")
    responses = {
        arm: read_responses(pair_dir / arm, questions, enabled) for arm, enabled in ARMS.items()
    }
    return summarize(questions, responses), questions, responses, baseline
