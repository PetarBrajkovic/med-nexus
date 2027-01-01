import csv
import json
import re
from hashlib import sha256
from pathlib import Path

from dataset import ManifestRow

DECISIONS = ("yes", "no", "maybe")
SAMPLE_SIZE = 50
INLINE_MARKER = re.compile(r"\[([1-9][0-9]{0,9})\]")


def nonblank(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def inline_markers(text: str) -> set[int]:
    rest = INLINE_MARKER.sub("", text)
    if "[" in rest or "]" in rest or not any(char.isalnum() for char in rest):
        raise ValueError("malformed inline evidence markers or missing claim text")
    return {int(marker) for marker in INLINE_MARKER.findall(text)}


def chunk_key(item: dict) -> tuple[str, int]:
    document_id = item.get("document_id")
    index = item.get("chunk_index")
    if not nonblank(document_id) or type(index) is not int or index < 0:
        raise ValueError("invalid chunk identity")
    return document_id, index


def cited_findings(response: dict, use_retrieval: bool) -> list[list[dict]]:
    if not isinstance(response, dict) or type(response.get("abstained")) is not bool:
        raise ValueError("missing boolean abstained status")
    chunks, citations, findings = (response.get(key) for key in (
        "chunks", "citations", "key_findings",
    ))
    for items in (chunks, citations, findings):
        if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
            raise ValueError("invalid chunks, citations or key_findings array")
    if not use_retrieval and (chunks or citations):
        raise ValueError("no-RAG response included evidence")

    chunks_by_key = {}
    for chunk in chunks:
        key = chunk_key(chunk)
        if key in chunks_by_key or not nonblank(chunk.get("text")):
            raise ValueError("duplicate chunk identity or missing original chunk text")
        chunks_by_key[key] = chunk

    if response["abstained"]:
        if (
            response.get("reason") != "insufficient_evidence"
            or "answer" not in response or response["answer"] is not None
            or "decision" not in response or response["decision"] is not None
            or findings or citations
        ):
            raise ValueError("inconsistent abstention")
        return []

    answer = response.get("answer")
    if not nonblank(answer) or response.get("decision") not in DECISIONS:
        raise ValueError("missing answer or valid decision")
    by_marker = {}
    for citation in citations:
        marker = citation.get("marker")
        key = chunk_key(citation)
        if type(marker) is not int or marker <= 0 or marker in by_marker:
            raise ValueError("invalid or duplicate citation marker")
        if key not in chunks_by_key:
            raise ValueError("citation does not resolve to a returned chunk")
        by_marker[marker] = {"marker": marker, "chunk": chunks_by_key[key]}

    markers = inline_markers(answer)
    if bool(markers) != use_retrieval or not markers <= by_marker.keys():
        raise ValueError("missing or unresolved inline evidence markers")

    evidence = []
    for finding in findings:
        refs = finding.get("citations")
        if (
            not nonblank(finding.get("text")) or not isinstance(refs, list)
            or bool(refs) != use_retrieval
            or any(type(ref) is not int or ref not in by_marker for ref in refs)
        ):
            raise ValueError("invalid finding text or unresolved finding citations")
        if not inline_markers(finding["text"]).issubset(refs):
            raise ValueError("inline finding markers conflict with finding citations")
        evidence.append([by_marker[ref] for ref in refs])
    return evidence


def sheet_text(value: str) -> str:
    if value[:1] in ("\t", "\r", "\n") or value.lstrip()[:1] in ("=", "+", "-", "@"):
        return "'" + value
    return value


def export_sheet(
    path: Path, questions: dict[str, ManifestRow], responses: dict[str, dict], seed: int,
) -> int:
    candidates = [qid for qid, response in responses.items() if not response["abstained"]]
    candidates.sort(key=lambda qid: (sha256(f"{seed}:{qid}".encode()).digest(), qid))
    sample = candidates[:SAMPLE_SIZE]
    rows = []
    for qid in sample:
        response = responses[qid]
        evidence = cited_findings(response, use_retrieval=True)
        for index, (finding, chunks) in enumerate(zip(response["key_findings"], evidence), 1):
            rows.append((
                sheet_text(qid), sheet_text(questions[qid]["question"]),
                sheet_text(response["answer"]), index, sheet_text(finding["text"]),
                json.dumps(chunks, ensure_ascii=False, indent=2), "",
            ))

    with path.open("x", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow((
            "question_id", "question", "answer", "finding_index", "key_finding",
            "cited_chunks", "label",
        ))
        writer.writerows(rows)
    return len(sample)
