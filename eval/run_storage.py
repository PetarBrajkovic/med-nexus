import json
import os
import re
from collections.abc import Iterator
from pathlib import Path
from typing import BinaryIO


def _json_line(value: dict) -> bytes:
    text = json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False)
    return (text + "\n").encode("utf-8")


def _sync(stream: BinaryIO) -> None:
    stream.flush()
    os.fsync(stream.fileno())


def _replace_json(path: Path, data: bytes) -> None:
    temporary = path.with_suffix(".json.tmp")
    with temporary.open("wb") as stream:
        stream.write(data)
        _sync(stream)
    temporary.replace(path)


def _reject_constant(_: str) -> None:
    raise ValueError("non-JSON number")


def _read_object(data: bytes, location: str) -> dict:
    try:
        value = json.loads(data.decode("utf-8"), parse_constant=_reject_constant)
    except ValueError:
        raise ValueError(f"{location}: invalid UTF-8 JSON") from None
    if not isinstance(value, dict):
        raise ValueError(f"{location}: expected a JSON object")
    return value


def _config_bytes(config: dict) -> bytes:
    if set(config) != {"revision", "model", "split", "seeds", "flags"}:
        raise ValueError("config requires revision, model, split, seeds and flags")
    for field in ("revision", "model"):
        if not isinstance(config[field], str) or not config[field].strip():
            raise ValueError(f"config {field} must be a nonempty string")
    if config["split"] not in ("tune", "report"):
        raise ValueError("config split must be tune or report")
    seeds = config["seeds"]
    if not isinstance(seeds, dict) or not all(
        isinstance(key, str) and type(value) is int for key, value in seeds.items()
    ):
        raise ValueError("config seeds must map names to integers")
    if not isinstance(config["flags"], dict):
        raise ValueError("config flags must be an object")
    return _json_line(config)


def _question_id(row: dict, location: str) -> str:
    question_id = row.get("question_id")
    if not isinstance(question_id, str) or not question_id.strip():
        raise ValueError(f"{location}: question_id must be a nonempty string")
    if not isinstance(row.get("response"), dict):
        raise ValueError(f"{location}: response must be a JSON object")
    return question_id


def _scan_results(stream: BinaryIO, seen: set[str]) -> Iterator[dict]:
    line_number = 0
    while True:
        start = stream.tell()
        line = stream.readline()
        if not line:
            return
        if not line.endswith(b"\n"):
            stream.seek(start)
            return
        line_number += 1
        location = f"results.jsonl line {line_number}"
        row = _read_object(line, location)
        question_id = _question_id(row, location)
        if question_id in seen:
            raise ValueError(f"{location}: duplicate question_id")
        seen.add(question_id)
        yield row


def iter_results(run_dir: Path) -> Iterator[dict]:
    with (run_dir / "results.jsonl").open("rb") as stream:
        yield from _scan_results(stream, set())


class RunStorage:
    def __init__(self, runs_dir: Path, run_id: str, config: dict) -> None:
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", run_id):
            raise ValueError("run_id must use lowercase letters, digits, _ or -")
        expected = _config_bytes(config)
        self.path = runs_dir / run_id
        self.path.mkdir(parents=True, exist_ok=True)
        config_path = self.path / "config.json"
        self._results_path = self.path / "results.jsonl"
        self._metrics_path = self.path / "metrics.json"
        if config_path.exists():
            stored = _read_object(config_path.read_bytes(), "config.json")
            if _config_bytes(stored) != expected:
                raise ValueError("incompatible run configuration; use a new run_id")
        else:
            if self._results_path.exists() or self._metrics_path.exists():
                raise ValueError("run has artifacts but no config.json")
            _replace_json(config_path, expected)

        if not self._results_path.exists():
            if self._metrics_path.exists():
                raise ValueError("run has metrics.json but no results.jsonl")
            self._results_path.touch(exist_ok=False)
        self._completed: set[str] = set()
        with self._results_path.open("r+b") as stream:
            for _ in _scan_results(stream, self._completed):
                pass
            end = stream.tell()
            if stream.read(1):
                stream.truncate(end)
                _sync(stream)

    def is_completed(self, question_id: str) -> bool:
        return question_id in self._completed

    def append_result(self, row: dict) -> bool:
        question_id = _question_id(row, "result")
        if self.is_completed(question_id):
            return False
        data = _json_line(row)
        with self._results_path.open("ab") as stream:
            stream.write(data)
            _sync(stream)
        self._completed.add(question_id)
        return True

    def write_metrics(self, metrics: dict) -> None:
        if not isinstance(metrics, dict):
            raise ValueError("metrics must be a JSON object")
        _replace_json(self._metrics_path, _json_line(metrics))
