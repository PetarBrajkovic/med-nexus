from copy import deepcopy
from dataclasses import replace
import unittest

from verify import Inventory, denial, s1, verify_deletion


class DeletionChecks(unittest.TestCase):
    def setUp(self):
        self.before = Inventory(
            documents={"pdf": {"title": "Survey"}, "other": {"pmid": "123"}},
            sections={("pdf", 0): {"summary": "Summary"}},
            jobs=({"id": 1},), users=({"id": 1, "role": "admin"},),
            uploads={"pdf.pdf": b"survey"},
            points={1: {"document_id": "pdf", "text": "Survey"},
                    2: {"document_id": "other", "text": "Unrelated evidence"}},
        )
        self.after = replace(deepcopy(self.before), documents={"other": {"pmid": "123"}},
                             sections={}, uploads={}, points={2: deepcopy(self.before.points[2])})

    def test_target_only_is_removed(self):
        verify_deletion(self.before, self.after, "pdf", "other")

    def test_requires_a_positive_baseline_in_each_store(self):
        for store in ("documents", "sections", "uploads", "points"):
            with self.subTest(store=store), self.assertRaises(s1.SmokeFailure):
                verify_deletion(replace(self.before, **{store: {}}), self.after, "pdf", "other")

    def test_rejects_leftovers_in_each_store(self):
        for store in ("documents", "sections", "uploads", "points"):
            with self.subTest(store=store), self.assertRaises(s1.SmokeFailure):
                verify_deletion(self.before, replace(self.after, **{store: getattr(self.before, store)}),
                                "pdf", "other")

    def test_rejects_lost_or_changed_unrelated_evidence(self):
        for changed in (replace(self.after, documents={}), replace(self.after, points={}),
                        replace(self.after, points={2: {"document_id": "other", "text": "Changed"}})):
            with self.subTest(changed=changed), self.assertRaises(s1.SmokeFailure):
                verify_deletion(self.before, changed, "pdf", "other")


class DenialChecks(unittest.TestCase):
    def test_distinguishes_role_denial_from_origin_denial(self):
        body = {"error": {"code": "untrusted_origin"}}
        denial("foreign write", 403, body, 403, "untrusted_origin")
        with self.assertRaises(s1.SmokeFailure):
            denial("regular user", 403, body, 403, "forbidden")
        with self.assertRaises(s1.SmokeFailure):
            denial("foreign write", 200, body, 403, "untrusted_origin")


if __name__ == "__main__":
    unittest.main()
