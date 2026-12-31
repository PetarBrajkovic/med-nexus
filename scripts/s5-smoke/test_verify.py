from copy import deepcopy
from datetime import datetime
import unittest

from verify import s1, verify_audit_response, verify_event, verify_retention, verify_snapshot


class SnapshotChecks(unittest.TestCase):
    def test_requires_exact_saved_response_and_metadata(self):
        item = {"id": "7", "kind": "answer", "question": "How many markers?", "abstained": False}
        original = {"answer": "37 [1]", "chunks": [{"text": "Exactly 37 blue markers.", "page": 3}]}
        detail = item | {"response": deepcopy(original)}
        verify_snapshot(detail, item, original)
        for bad in (detail | {"id": "8"}, detail | {"response": original | {"chunks": []}}):
            with self.subTest(bad=bad), self.assertRaises(s1.SmokeFailure):
                verify_snapshot(bad, item, original)


class AuditChecks(unittest.TestCase):
    def setUp(self):
        self.stamp = datetime(2026, 1, 1)
        self.failed = {"id": 1, "actor_user_id": None, "action": "login_failed", "target_type": None,
                       "target_id": None, "details": {"email": "smoke@example.org"}, "created_at": self.stamp}
        self.asked = self.failed | {"id": 2, "actor_user_id": 3, "action": "question_asked",
                                    "details": {"document_ids": ["cited-id"]}}
        self.deleted = self.asked | {"id": 3, "action": "history_deleted", "target_type": "search_history",
                                     "target_id": "7", "details": {}}
        self.public = {"items": [
            {"id": "2", "actor_user_id": "3", "action": "question_asked", "target_type": None,
             "target_id": None, "created_at": "2026-01-01T00:00:00Z"},
            {"id": "1", "actor_user_id": None, "action": "login_failed", "target_type": None,
             "target_id": None, "created_at": "2026-01-01T00:00:00Z"},
        ], "has_more": False}

    def test_audit_response_requires_exact_redacted_projection(self):
        rows = [self.asked, self.failed]
        verify_audit_response(self.public, rows)
        for field in ("details", "email", "question", "text", "password"):
            leaked = deepcopy(self.public)
            leaked["items"][1][field] = "unexpected"
            with self.subTest(field=field), self.assertRaises(s1.SmokeFailure):
                verify_audit_response(leaked, rows)
        with self.assertRaises(s1.SmokeFailure):
            verify_audit_response(self.public | {"items": list(reversed(self.public["items"]))}, rows)

    def test_retention_requires_original_event_and_details(self):
        before = [self.asked, self.failed]
        verify_retention(before, [self.deleted, *before])
        for after in ([self.deleted, self.failed], [self.deleted, self.asked | {"details": {}}, self.failed]):
            with self.subTest(after=after), self.assertRaises(s1.SmokeFailure):
                verify_retention(before, after)

    def test_event_requires_unique_correlated_actor_and_target(self):
        verify_event([self.deleted], "history_deleted", 3, {}, target_type="search_history", target_id="7")
        for actor, target, rows in ((4, "7", [self.deleted]), (3, "8", [self.deleted]),
                                    (3, "7", [self.deleted, self.deleted])):
            with self.subTest(actor=actor, target=target), self.assertRaises(s1.SmokeFailure):
                verify_event(rows, "history_deleted", actor, {}, target_type="search_history", target_id=target)

    def test_event_rejects_sensitive_database_details(self):
        verify_event([self.asked], "question_asked", 3, {"document_ids": ["cited-id"]})
        leaked = self.asked | {"details": self.asked["details"] | {"question": "private question"}}
        with self.assertRaises(s1.SmokeFailure):
            verify_event([leaked], "question_asked", 3, {"document_ids": ["cited-id"]})


if __name__ == "__main__":
    unittest.main()
