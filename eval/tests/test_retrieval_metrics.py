import unittest
from uuid import UUID

from retrieval_metrics import UnmappedDocumentError, score_retrieval


def document_id(number):
    return str(UUID(int=number))


def question(question_id, gold_pmid, *, held_out=False):
    return {
        "question_id": question_id,
        "question": "Illustrative question?",
        "gold_pmid": gold_pmid,
        "decision": "yes",
        "held_out": held_out,
    }


def response(*document_numbers):
    return {
        "chunks": [
            {
                "document_id": document_id(number),
                "chunk_index": index,
                "text": "Illustrative chunk.",
                "page": None,
                "section": "Abstract",
                "score": 0.5,
            }
            for index, number in enumerate(document_numbers)
        ]
    }


class RetrievalMetricsTests(unittest.TestCase):
    def test_hand_calculated_run(self):
        rows = [
            (question("repeated", "200"), response(1, 1, 3, 2, 2)),
            (question("absent", "300"), response(1, 2)),
            (question("empty", "400"), response()),
            (question("excluded", "200", held_out=True), response(2)),
        ]
        mapping = {document_id(1): "100", document_id(2): "200", document_id(3): "100"}

        metrics = score_retrieval(rows, mapping)

        self.assertEqual(metrics["scored_count"], 3)
        self.assertEqual(metrics["held_out_count"], 1)
        self.assertEqual(metrics["recall_at"], {"1": 0, "3": 1 / 3, "5": 1 / 3, "10": 1 / 3})
        self.assertAlmostEqual(metrics["mrr"], 1 / 6)
        self.assertEqual(metrics["per_question"], {
            "repeated": {
                "gold_rank": 2,
                "unique_document_count": 2,
                "recall_at": {"1": 0, "3": 1, "5": 1, "10": 1},
                "reciprocal_rank": 0.5,
            },
            "absent": {
                "gold_rank": None,
                "unique_document_count": 2,
                "recall_at": {"1": 0, "3": 0, "5": 0, "10": 0},
                "reciprocal_rank": 0.0,
            },
            "empty": {
                "gold_rank": None,
                "unique_document_count": 0,
                "recall_at": {"1": 0, "3": 0, "5": 0, "10": 0},
                "reciprocal_rank": 0.0,
            },
        })

    def test_equal_scores_follow_response_order(self):
        mapping = {document_id(1): "100", document_id(2): "200"}
        rows = [
            (question("gold_first", "200"), response(2, 1)),
            (question("gold_second", "200"), response(1, 2)),
        ]

        metrics = score_retrieval(rows, mapping)

        self.assertEqual(metrics["per_question"]["gold_first"]["gold_rank"], 1)
        self.assertEqual(metrics["per_question"]["gold_second"]["gold_rank"], 2)
        self.assertEqual(metrics["recall_at"]["1"], 0.5)
        self.assertEqual(metrics["mrr"], 0.75)

    def test_document_rank_cutoffs_do_not_truncate_mrr(self):
        mapping = {document_id(i): str(100 + i) for i in range(1, 12)}
        ranked_chunks = response(1, 1, *range(2, 12))
        cases = [
            (1, (1, 1, 1, 1), 1.0),
            (2, (0, 1, 1, 1), 0.5),
            (3, (0, 1, 1, 1), 1 / 3),
            (4, (0, 0, 1, 1), 0.25),
            (5, (0, 0, 1, 1), 0.2),
            (6, (0, 0, 0, 1), 1 / 6),
            (10, (0, 0, 0, 1), 0.1),
            (11, (0, 0, 0, 0), 1 / 11),
        ]
        for rank, recalls, reciprocal_rank in cases:
            with self.subTest(rank=rank):
                rows = [(question("cutoff", str(100 + rank)), ranked_chunks)]
                metrics = score_retrieval(rows, mapping)
                self.assertEqual(metrics["per_question"]["cutoff"]["gold_rank"], rank)
                self.assertEqual(metrics["recall_at"], dict(zip(("1", "3", "5", "10"), recalls)))
                self.assertAlmostEqual(metrics["mrr"], reciprocal_rank)

    def test_unmapped_uuid_is_an_error_even_after_a_gold_hit(self):
        rows = [(question("broken", "100"), response(1, 2))]
        for mapping in (
            {document_id(1): "100"},
            {document_id(1): "100", document_id(2): None},
        ):
            with self.subTest(mapping=mapping):
                with self.assertRaises(UnmappedDocumentError) as caught:
                    score_retrieval(rows, mapping)
                self.assertEqual(caught.exception.question_id, "broken")
                self.assertEqual(caught.exception.document_id, document_id(2))
                self.assertIn("no PMID mapped", str(caught.exception))

    def test_no_scorable_questions_leave_aggregate_metrics_undefined(self):
        held_out = (question("excluded", "100", held_out=True), response(1))
        for rows, held_out_count in (([], 0), ([held_out], 1)):
            with self.subTest(held_out_count=held_out_count):
                self.assertEqual(score_retrieval(rows, {}), {
                    "scored_count": 0,
                    "held_out_count": held_out_count,
                    "recall_at": {"1": None, "3": None, "5": None, "10": None},
                    "mrr": None,
                    "per_question": {},
                })

    def test_missing_chunks_is_not_an_empty_search(self):
        rows = [(question("broken", "100"), {"detail": "search unavailable"})]
        with self.assertRaisesRegex(KeyError, "chunks"):
            score_retrieval(rows, {})

    def test_duplicate_questions_cannot_overwrite_paired_values(self):
        row = (question("duplicate", "100"), response())
        with self.assertRaisesRegex(ValueError, "Duplicate question_id: 'duplicate'"):
            score_retrieval([row, row], {})
