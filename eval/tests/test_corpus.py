import io
import json
import sys
import tempfile
import unittest
from email.message import Message
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch
from urllib.request import HTTPHandler
from urllib.response import addinfourl
from uuid import UUID

from corpus import build_plan, compare_membership, freeze, json_bytes, load_plan, read_manifests
from corpus.__main__ import run_corpus, wait_for_job
from corpus.live import (Service, isolated_target, login, mysql_documents, qdrant_documents,
                         resolve_neighbors, submit)
from dataset import HELD_OUT_PER_SPLIT, SPLIT_SIZE


def uuid(number: int) -> str:
    return str(UUID(int=number))


def write_manifests(root: Path, size: int = 2, held: int = 1) -> None:
    for split, start in (("tune", 1), ("report", size + 1)):
        with (root / f"{split}.jsonl").open("wb") as manifest:
            for offset in range(size):
                pmid = str(start + offset)
                row = {"question_id": pmid, "question": "What was measured?", "gold_pmid": pmid,
                       "decision": "yes", "held_out": offset < held}
                manifest.write((json.dumps(row) + "\n").encode())


def rows(pmids, status="indexed") -> dict:
    return {uuid(int(pmid)): {"pmid": pmid, "source": "pubmed", "status": status, "deleting": False}
            for pmid in pmids}


class CorpusPlanTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.corpus = self.root / "frozen"
        self.origin = "http://127.0.0.1:18000"

    def test_full_e01_manifests_subtract_every_excluded_gold_even_as_neighbor(self):
        write_manifests(self.root, SPLIT_SIZE, HELD_OUT_PER_SPLIT)
        inputs = read_manifests(self.root, False)
        seeds = inputs["seeds"]
        neighbors = {}
        for index, pmid in enumerate(seeds):
            neighbors[pmid] = [seeds[(index + 1) % len(seeds)]] + [str(2000 + n) for n in range(9)]
        plan = build_plan(inputs, neighbors)
        self.assertEqual(plan["counts"], {"seeds": 1000, "excluded_golds": 200,
                                         "expanded_unique": 1009, "distractors": 9, "final": 809})
        self.assertEqual(plan["held_out_returned_as_neighbors"], inputs["excluded_pmids"])
        self.assertTrue(set(plan["final_pmids"]).isdisjoint(inputs["excluded_pmids"]))
        with self.assertRaisesRegex(ValueError, "every seed"):
            build_plan(inputs, {k: v for k, v in neighbors.items() if k != "1"})

    def test_freeze_resumes_without_reresolving_and_checks_manifest_and_plan_integrity(self):
        write_manifests(self.root)
        first = Mock(side_effect=[["3", "50"], ValueError("HTTP 503")])
        with self.assertRaisesRegex(ValueError, "503"):
            freeze(self.root, self.corpus, True, self.origin, first)
        self.assertFalse((self.corpus / "plan.json").exists())
        self.assertEqual([call.args[0] for call in first.call_args_list], ["1", "2"])
        second = Mock(side_effect=[["1", "50"], ["51"], ["3"]])
        plan = freeze(self.root, self.corpus, True, self.origin, second)
        self.assertEqual([call.args[0] for call in second.call_args_list], ["2", "3", "4"])
        self.assertEqual(plan["final_pmids"], ["2", "4", "50", "51"])
        self.assertEqual(plan["neighbor_shortfalls"], {"1": 2, "2": 2, "3": 1, "4": 1})
        stored, sha = load_plan(self.root, self.corpus, True)
        self.assertEqual(stored, plan)
        self.assertRegex(sha, r"^[0-9a-f]{64}$")
        with self.assertRaisesRegex(ValueError, "expected 500"):
            load_plan(self.root, self.corpus, False)
        with self.assertRaisesRegex(ValueError, "already frozen"):
            freeze(self.root, self.corpus, True, self.origin, second)
        path = self.corpus / "plan.json"
        path.write_bytes(json_bytes(plan | {"final_pmids": ["1", "2", "4", "50", "51"]}))
        with self.assertRaisesRegex(ValueError, "disagrees"):
            load_plan(self.root, self.corpus, True)
        path.write_bytes(json_bytes(plan))
        manifest = self.root / "report.jsonl"
        manifest.write_bytes(manifest.read_bytes().replace(b"measured", b"recorded"))
        with self.assertRaisesRegex(ValueError, "disagrees"):
            load_plan(self.root, self.corpus, True)

    def test_bad_neighbor_does_not_create_a_plan(self):
        write_manifests(self.root)
        for bad in (["1"], ["7", "7"], ["01"], [str(n) for n in range(10, 21)]):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "invalid neighbor"):
                freeze(self.root, self.corpus, True, self.origin, lambda _: bad)
        self.assertFalse((self.corpus / "plan.json").exists())


class MembershipTest(unittest.TestCase):
    def setUp(self):
        self.plan = build_plan({"seeds": ["1", "2"], "excluded_pmids": ["1"]},
                               {"1": ["3"], "2": ["1"]})

    def test_membership_is_the_intersection_of_indexed_rows_and_actual_points(self):
        actual = rows(["2", "3"])
        report = compare_membership(self.plan, actual, {uuid(2): 2, uuid(3): 1})
        self.assertTrue(report["verified"])
        self.assertEqual(report["actual_pmids_sha256"], report["expected_pmids_sha256"])
        self.assertEqual(report["counts"]["qdrant_points"], 3)
        report = compare_membership(self.plan, actual, {uuid(2): 3})
        self.assertFalse(report["verified"])
        self.assertEqual(report["missing_pmids"], ["3"])
        self.assertEqual(report["problems"]["indexed_without_points"], ["3"])

    def test_leaked_neighbor_or_orphan_blocks_even_when_all_expected_are_present(self):
        report = compare_membership(self.plan, rows(["1", "2", "3", "4"]),
                                    {uuid(i): 1 for i in [1, 2, 3, 4, 5]})
        self.assertFalse(report["verified"])
        self.assertFalse(report["missing_pmids"])
        self.assertEqual(report["problems"]["held_out_pmids"], ["1"])
        self.assertEqual(report["problems"]["unexpected_pmids"], ["1", "4"])
        self.assertEqual(report["problems"]["orphan_point_documents"], [uuid(5)])

    def test_failed_row_with_points_blocks_as_partial_write(self):
        report = compare_membership(self.plan, rows(["2"], "failed"), {uuid(2): 1})
        self.assertFalse(report["verified"])
        self.assertEqual(report["not_indexed"], {"2": "failed"})
        self.assertEqual(report["problems"]["points_without_indexed_status"], [uuid(2)])
        self.assertEqual(report["missing_mysql_rows"], ["3"])


class ImportTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        write_manifests(self.root)
        inputs = read_manifests(self.root, True)
        self.plan = build_plan(inputs, {k: [] for k in inputs["seeds"]})
        self.target = {"database": "eval_test"}
        self.rows = {}
        self.points = {}
        self.rust = Mock()
        self.connect = Mock(return_value=self.rust)
        self.snapshot = lambda: (self.rows, self.points)

    def run_command(self, command="import", target=None):
        return run_corpus(command, self.root, self.plan, "plan-hash", target or self.target,
                          self.snapshot, self.connect, 30)

    def test_partial_import_blocks_then_resubmits_only_missing_ids(self):
        def wire(method, path, code, body=None):
            if method == "POST":
                self.assertEqual((path, code), ("/api/imports/pubmed", 202))
                self.assertEqual(body["similar_per_pmid"], 0)
                return {"job_id": 42 if not self.rows else 43}
            if path.endswith("/42"):
                self.rows.update(rows(["2"]))
                self.points[uuid(2)] = 1
                return {"id": 42, "kind": "pubmed", "status": "completed", "total": 2,
                        "indexed": 1, "skipped": 0, "failed": 1}
            self.rows.update(rows(["4"]))
            self.points[uuid(4)] = 1
            return {"id": 43, "kind": "pubmed", "status": "completed", "total": 1,
                    "indexed": 1, "skipped": 0, "failed": 0}

        self.rust.json.side_effect = wire
        with self.assertRaisesRegex(ValueError, "not verified"):
            self.run_command()
        report = json.loads((self.root / "verification.json").read_bytes())
        self.assertEqual(report["missing_pmids"], ["4"])
        self.assertFalse(report["verified"])
        self.assertTrue(self.run_command()["verified"])
        self.assertTrue(self.run_command("verify")["verified"])
        posts = [call.args[3]["pmids"] for call in self.rust.json.call_args_list if call.args[0] == "POST"]
        self.assertEqual(posts, [["2", "4"], ["4"]])
        self.points[uuid(1)] = 1
        with self.assertRaisesRegex(ValueError, "not verified"):
            self.run_command("verify")
        self.assertFalse(json.loads((self.root / "verification.json").read_bytes())["verified"])

    def test_poll_failure_resumes_same_job_and_verify_refuses_active_job(self):
        self.rust.json.side_effect = [{"job_id": 42}, ValueError("GET: HTTP 503")]
        with self.assertRaisesRegex(ValueError, "503"):
            self.run_command()
        self.assertFalse((self.root / "verification.json").exists())
        with self.assertRaisesRegex(ValueError, "finish the recorded"):
            self.run_command("verify")
        self.rows = rows(["2", "4"])
        self.points = {uuid(2): 1, uuid(4): 1}
        self.rust.json.side_effect = [{"id": 42, "kind": "pubmed", "status": "interrupted", "total": 2,
                                      "indexed": 1, "skipped": 0, "failed": 0}]
        self.assertTrue(self.run_command()["verified"])
        self.rust.json.assert_called_with("GET", "/api/imports/42", 200)
        with self.assertRaisesRegex(ValueError, "does not match"):
            self.run_command(target={"database": "eval_other"})

    def test_ambiguous_receipt_is_never_reposted(self):
        self.rust.json.side_effect = ValueError("POST: timeout")
        with self.assertRaisesRegex(ValueError, "timeout"):
            self.run_command()
        with self.assertRaisesRegex(ValueError, "receipt missing"):
            self.run_command()
        self.assertEqual(self.rust.json.call_count, 1)

    def test_completed_counters_cannot_substitute_for_index_membership(self):
        self.rust.json.side_effect = [{"job_id": 42}, {"id": 42, "kind": "pubmed", "status": "completed",
                                                      "total": 2, "indexed": 2, "skipped": 0, "failed": 0}]
        with self.assertRaisesRegex(ValueError, "not verified"):
            self.run_command()
        report = json.loads((self.root / "verification.json").read_bytes())
        self.assertEqual(report["problems"]["job_membership_mismatch"], [42])
        self.assertEqual(report["missing_pmids"], ["2", "4"])

    def test_dirty_first_target_is_refused_before_login_or_import(self):
        self.rows = rows(["2"])
        with self.assertRaisesRegex(ValueError, "empty disposable"):
            self.run_command()
        self.connect.assert_not_called()
        self.assertFalse((self.root / "import.json").exists())

    @patch("corpus.__main__.monotonic", side_effect=[0, 31])
    def test_poll_timeout_retains_job_id(self, clock):
        self.rust.json.return_value = {"id": 42, "kind": "pubmed", "status": "running"}
        with self.assertRaisesRegex(ValueError, "42 still running"):
            wait_for_job(self.rust, 42, 2, 30)


class LiveWireTest(unittest.TestCase):
    def test_loopback_disposable_names_and_distinct_ports_required(self):
        args = ["http://127.0.0.1:13000", "http://127.0.0.1:18000", "http://127.0.0.1:16333",
                "eval_97", 13306, "eval_97"]
        self.assertEqual(isolated_target(*args)["database"], "eval_97")
        for index, value in ((0, "http://127.0.0.1:13000/login"), (1, "http://nonlocal.test:18000"),
                             (2, "http://127.0.0.1:18000"), (3, "mednexus"), (5, "mednexus")):
            bad = args.copy()
            bad[index] = value
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                isolated_target(*bad)

    def test_origin_cookie_and_authenticated_import_wire(self):
        origin = "http://127.0.0.1:13000"
        calls = []

        class InMemoryHTTP(HTTPHandler):
            handler_order = HTTPHandler.handler_order - 1

            def http_open(handler, request):
                headers = Message()
                body = json.loads(request.data)
                calls.append((request.full_url, request.get_method(), request.get_header("Origin"), body))
                if request.full_url.endswith("/api/login"):
                    headers["Set-Cookie"] = "mednexus_session=fixture; Path=/; HttpOnly; SameSite=Lax"
                    result, status = {"role": "admin"}, 200
                else:
                    self.assertEqual(request.get_header("Cookie"), "mednexus_session=fixture")
                    result, status = {"job_id": 42}, 202
                response = addinfourl(io.BytesIO(json_bytes(result)), headers, request.full_url, status)
                response.msg = "ok"
                return response

        rust = Service(origin)
        rust.opener.add_handler(InMemoryHTTP())
        with patch.object(HTTPHandler, "do_open", side_effect=AssertionError("unexpected network call")):
            login(rust, "fixture@example.test", "fixture-password")
            self.assertEqual(submit(rust, ["2", "4"]), 42)
        self.assertEqual(calls[-1], (origin + "/api/imports/pubmed", "POST", origin,
                                     {"pmids": ["2", "4"], "similar_per_pmid": 0}))

    def test_resolver_echo_and_exact_neighbor_limit(self):
        service = Mock()
        service.json.return_value = {"pmids": ["2", "1", "3"]}
        self.assertEqual(resolve_neighbors(service, "2"), ["1", "3"])
        service.json.assert_called_with("POST", "/pubmed/resolve", 200,
                                        {"pmids": ["2"], "similar_per_pmid": 10})
        with self.assertRaisesRegex(ValueError, "did not echo"):
            resolve_neighbors(service, "1")

    def test_qdrant_scroll_reads_all_points_and_fails_on_nonadvancing_cursor(self):
        service = Mock()
        first = {"result": {"points": [{"id": uuid(100), "payload": {"document_id": uuid(2)}}],
                            "next_page_offset": uuid(101)}}
        second = {"result": {"points": [{"id": uuid(101), "payload": {"document_id": uuid(3)}}],
                             "next_page_offset": None}}
        service.json.side_effect = [first, second]
        self.assertEqual(qdrant_documents(service, "eval_97"), {uuid(2): 1, uuid(3): 1})
        service.json.assert_called_with("POST", "/collections/eval_97/points/scroll", 200,
                                        {"limit": 256, "with_payload": ["document_id"],
                                         "with_vector": False, "offset": uuid(101)})
        second["result"]["next_page_offset"] = uuid(101)
        service.json.side_effect = [first, second]
        with self.assertRaisesRegex(ValueError, "did not advance"):
            qdrant_documents(service, "eval_97")

    def test_mysql_reader_executes_one_unfiltered_select(self):
        connect = MagicMock()
        cursor = connect.return_value.cursor.return_value.__enter__.return_value
        cursor.fetchall.return_value = [(UUID(int=2).bytes, "pubmed", "2", "indexed", 0)]
        pymysql = SimpleNamespace(connect=connect, Error=RuntimeError)
        with patch.dict(sys.modules, {"pymysql": pymysql}):
            result = mysql_documents({"database": "eval_97", "mysql_port": 13306}, "reader", "fixture")
        self.assertEqual(result, rows(["2"]))
        self.assertEqual(cursor.execute.call_count, 1)
        cursor.execute.assert_called_with("SELECT id, source, pmid, status, deleting FROM documents")
        self.assertEqual(connect.call_args.kwargs["database"], "eval_97")
