from collections.abc import Iterable, Mapping, Sequence
from statistics import fmean
from typing import TypedDict

CUTOFFS = (1, 3, 5, 10)


class RetrievalQuestion(TypedDict):
    question_id: str
    gold_pmid: str
    held_out: bool


class SearchChunk(TypedDict):
    document_id: str


class SearchResponse(TypedDict):
    chunks: Sequence[SearchChunk]


class QuestionMetrics(TypedDict):
    gold_rank: int | None
    unique_document_count: int
    recall_at: dict[str, int]
    reciprocal_rank: float


class RetrievalMetrics(TypedDict):
    scored_count: int
    held_out_count: int
    recall_at: dict[str, float | None]
    mrr: float | None
    per_question: dict[str, QuestionMetrics]


class UnmappedDocumentError(ValueError):
    def __init__(self, question_id: str, document_id: str):
        self.question_id = question_id
        self.document_id = document_id
        super().__init__(f"Question {question_id!r}: no PMID mapped for document {document_id!r}")


def score_retrieval(
    joined_rows: Iterable[tuple[RetrievalQuestion, SearchResponse]],
    pmid_by_document_id: Mapping[str, str | None],
) -> RetrievalMetrics:
    seen_questions: set[str] = set()
    held_out_count = 0
    per_question: dict[str, QuestionMetrics] = {}
    for question, response in joined_rows:
        question_id = question["question_id"]
        if question_id in seen_questions:
            raise ValueError(f"Duplicate question_id: {question_id!r}")
        seen_questions.add(question_id)
        if question["held_out"]:
            held_out_count += 1
            continue

        ranks: dict[str, int] = {}
        for chunk in response["chunks"]:
            document_id = chunk["document_id"]
            pmid = pmid_by_document_id.get(document_id)
            if pmid is None:
                raise UnmappedDocumentError(question_id, document_id)
            ranks.setdefault(pmid, len(ranks) + 1)

        gold_rank = ranks.get(question["gold_pmid"])
        per_question[question_id] = {
            "gold_rank": gold_rank,
            "unique_document_count": len(ranks),
            "recall_at": {str(k): int(gold_rank is not None and gold_rank <= k) for k in CUTOFFS},
            "reciprocal_rank": 0.0 if gold_rank is None else 1 / gold_rank,
        }

    return {
        "scored_count": len(per_question),
        "held_out_count": held_out_count,
        "recall_at": {
            str(k): fmean(row["recall_at"][str(k)] for row in per_question.values())
            if per_question else None
            for k in CUTOFFS
        },
        "mrr": fmean(row["reciprocal_rank"] for row in per_question.values()) if per_question else None,
        "per_question": per_question,
    }
