from copy import deepcopy
from io import BytesIO
import unittest

from pypdf import PdfReader

from fixtures import PAGE_TEXT, PDF_NAME, pdf_bytes
from verify import page_three_markers, pdf_inventory, s1


class Fixtures(unittest.TestCase):
    def test_selectable_fixture_has_verbatim_text_on_pages_one_and_three(self):
        pages = PdfReader(BytesIO(pdf_bytes()), strict=True).pages
        self.assertEqual(len(pages), 3)
        self.assertEqual([page.extract_text() for page in pages], [PAGE_TEXT[1], "", PAGE_TEXT[3]])

    def test_image_fixture_draws_an_image_without_text(self):
        pages = PdfReader(BytesIO(pdf_bytes(image_only=True)), strict=True).pages
        self.assertEqual(len(pages), 1)
        page = pages[0]
        self.assertEqual(page.extract_text(), "")
        self.assertEqual(len(page.images), 1)
        self.assertIn((['/Im'], b'Do'), page.get_contents().operations)


class EvidenceChecks(unittest.TestCase):
    def setUp(self):
        self.points = [{"id": index, "payload": {"document_id": "pdf", "chunk_index": index,
                                                "page": page, "text": text}}
                       for index, (page, text) in enumerate(PAGE_TEXT.items())]

    def test_requires_original_text_locations_and_one_point_per_page(self):
        self.assertEqual(set(pdf_inventory(self.points, "pdf")), {("pdf", 0), ("pdf", 1)})
        altered = deepcopy(self.points)
        altered[1]["payload"]["page"] = 2
        missing = self.points[:1]
        repeated = self.points + [{"id": 2, "payload": self.points[1]["payload"]}]
        generated = deepcopy(self.points)
        generated[1]["payload"]["text"] = "37 markers were found."
        for label, points in (("wrong page", altered), ("missing", missing), ("duplicate", repeated),
                              ("summary instead of original", generated)):
            with self.subTest(label=label), self.assertRaises(s1.SmokeFailure):
                pdf_inventory(points, "pdf")

    def test_citation_uses_document_and_chunk_not_row_position(self):
        points = pdf_inventory(self.points, "pdf")
        result = {"answer": "The survey recorded 37 blue trail markers [4].", "citations": [
            {"marker": 9, "document_id": "pdf", "chunk_index": 0, "title": PDF_NAME},
            {"marker": 4, "document_id": "pdf", "chunk_index": 1, "title": PDF_NAME},
        ]}
        self.assertEqual(page_three_markers(result, points), [(4, ("pdf", 1))])
        for wrong in ({"document_id": "other"}, {"chunk_index": 0}, {"marker": 5}):
            with self.subTest(wrong=wrong), self.assertRaises(s1.SmokeFailure):
                altered = deepcopy(result)
                altered["citations"][1].update(wrong)
                page_three_markers(altered, points)


if __name__ == "__main__":
    unittest.main()
