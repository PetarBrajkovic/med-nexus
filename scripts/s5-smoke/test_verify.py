from copy import deepcopy
from datetime import datetime
import unittest
from unittest.mock import Mock

from verify import deny_audit, s1, verify_audit_events, verify_audit_response, verify_retention, verify_snapshot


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
        self.events = {
            ("login_failed", None, None, None): {"email": "smoke@example.org"},
            ("question_asked", 3, None, None): {"document_ids": ["cited-id"]},
            ("history_deleted", 3, "search_history", "7"): {},
        }
        self.rows = [self.deleted, self.asked, self.failed]
        self.public = {"items": [
            {"id": "3", "actor_user_id": "3", "action": "history_deleted", "target_type": "search_history",
             "target_id": "7", "created_at": "2026-01-01T00:00:00Z"},
            {"id": "2", "actor_user_id": "3", "action": "question_asked", "target_type": None,
             "target_id": None, "created_at": "2026-01-01T00:00:00Z"},
            {"id": "1", "actor_user_id": None, "action": "login_failed", "target_type": None,
             "target_id": None, "created_at": "2026-01-01T00:00:00Z"},
        ], "has_more": False}

    def test_audit_response_requires_exact_redacted_projection(self):
        verify_audit_response(self.public, self.rows, self.events)
        for field in ("details", "email", "question", "text", "password"):
            leaked = deepcopy(self.public)
            leaked["items"][1][field] = "unexpected"
            with self.subTest(field=field), self.assertRaises(s1.SmokeFailure):
                verify_audit_response(leaked, self.rows, self.events)
        with self.assertRaises(s1.SmokeFailure):
            reversed_body = self.public | {"items": list(reversed(self.public["items"]))}
            verify_audit_response(reversed_body, self.rows, self.events)

    def test_audit_response_rejects_sensitive_values_even_when_database_matches(self):
        for index in (0, 2):
            email = self.failed["details"]["email"]
            rows = self.rows.copy()
            rows[index] = rows[index] | {"target_id": email}
            leaked = deepcopy(self.public)
            leaked["items"][index]["target_id"] = email
            with self.subTest(index=index), self.assertRaises(s1.SmokeFailure):
                verify_audit_response(leaked, rows, self.events)

    def test_retention_requires_original_event_and_details(self):
        before = [self.asked, self.failed]
        verify_retention(before, [self.deleted, *before])
        for after in ([self.deleted, self.failed], [self.deleted, self.asked | {"details": {}}, self.failed]):
            with self.subTest(after=after), self.assertRaises(s1.SmokeFailure):
                verify_retention(before, after)

    def test_events_require_unique_correlated_actor_and_target(self):
        verify_audit_events(self.rows, self.events)
        for rows in (
            [self.deleted | {"actor_user_id": 4}, self.asked, self.failed],
            [self.deleted | {"target_id": "8"}, self.asked, self.failed],
            [self.deleted, self.deleted, self.asked, self.failed],
            [self.asked, self.failed],
        ):
            with self.subTest(rows=rows), self.assertRaises(s1.SmokeFailure):
                verify_audit_events(rows, self.events)

    def test_events_reject_sensitive_database_details(self):
        leaked = self.asked | {"details": self.asked["details"] | {"question": "private question"}}
        with self.assertRaises(s1.SmokeFailure):
            verify_audit_events([self.deleted, leaked, self.failed], self.events)

    def test_audit_denials_require_only_the_exact_error_envelope(self):
        for status, code, message in ((401, "unauthorized", "Sign in required."),
                                      (403, "forbidden", "Admin role required.")):
            with self.subTest(status=status):
                page = Mock()
                response = page.request.get.return_value
                response.status = status
                error = {"code": code, "message": message}
                response.json.return_value = {"error": error}
                deny_audit(page, status, code, message)
                records = self.public["items"]
                for leaked in ({"error": error, "items": records},
                               {"error": error | {"items": records}},
                               {"error": error | {"message": "smoke@example.org"}}):
                    response.json.return_value = leaked
                    with self.assertRaises(s1.SmokeFailure):
                        deny_audit(page, status, code, message)


if __name__ == "__main__":
    unittest.main()
