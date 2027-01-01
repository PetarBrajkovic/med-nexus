import io
import json
import tempfile
import unittest
from contextlib import nullcontext, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError
from uuid import UUID

from corpus import compare_membership, digest, freeze, write_json
from corpus.live import isolated_target
from retrieval_runner import read_manifest, run_sweep
from retrieval_runner.__main__ import main
from retrieval_runner.clients import lookup_pmids, search_client
from run_storage import iter_results


def uuid(number):
    return str(UUID(int=number))


def question(pmid, *, held_out=False):
    return {"question_id": pmid, "question": f"Example question {pmid}?", "gold_pmid": pmid,
            "decision": "yes", "held_out": held_out}


def response(*docs):
    return {"chunks": [
        {"document_id": uuid(doc), "chunk_index": index, "text": "Example chunk",
         "page": None, "section": "Abstract", "score": 0.5}
        for index, doc in enumerate(docs)
    ]}


def lookup(ids):
    return {doc_id: str(100 + UUID(doc_id).int) for doc_id in ids}


class SweepTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.config = {
            "revision": "test", "model": "test", "split": "report",
            "seeds": {"split": 94}, "flags": {},
        }
        self.questions = [question("102"), question("111"), question("900", held_out=True)]

    def test_all_arms_persist_identical_question_sets_and_document_metrics(self):
        def search(request):
            if request["query"] == self.questions[0]["question"]:
                return response(1, 1, 2)
            if request["query"] == self.questions[1]["question"]:
                return response(1, 1, *range(2, 12))
            return response()

        request = Mock(side_effect=search)
        resolve = Mock(side_effect=lookup)
        metrics = run_sweep(self.root, "smoke", self.questions, self.config, request, resolve)
        expected = {f"smoke-{mode}-{flag}" for mode in ("dense", "sparse", "hybrid")
                    for flag in ("on", "off")}
        self.assertEqual(set(metrics), expected)
        self.assertEqual(request.call_count, 18)
        self.assertEqual(resolve.call_count, 12)
        resolve.assert_any_call([uuid(1), uuid(2)])
        for name in expected:
            with self.subTest(arm=name):
                path = self.root / name
                _, mode, flag = name.split("-")
                flags = {"retrieval": mode, "rerank": flag == "on", "top_k": 50}
                for q in self.questions:
                    request.assert_any_call({"query": q["question"], **flags})
                config = json.loads((path / "config.json").read_bytes())
                self.assertEqual({k: config["flags"][k] for k in flags}, flags)
                rows = list(iter_results(path))
                self.assertEqual([row["question_id"] for row in rows], ["102", "111", "900"])
                self.assertEqual(rows[0]["response"], response(1, 1, 2))
                self.assertEqual(rows[0]["pmid_by_document_id"], lookup([uuid(1), uuid(2)]))
                self.assertEqual(rows[0]["unique_document_count"], 2)
                self.assertEqual(rows[0]["document_shortfall"], 8)
                snapshot = json.loads((path / "metrics.json").read_bytes())
                self.assertEqual(snapshot, metrics[name])
                self.assertEqual(snapshot["document_shortfalls"], {"102": 8, "900": 10})
                self.assertEqual(snapshot["scored_count"], 2)
                self.assertEqual(snapshot["held_out_count"], 1)
                self.assertEqual(set(snapshot["per_question"]), {"102", "111"})
                self.assertEqual(snapshot["per_question"]["102"]["gold_rank"], 2)
                self.assertEqual(snapshot["per_question"]["111"]["gold_rank"], 11)
                self.assertEqual(snapshot["recall_at"]["10"], 0.5)
                self.assertAlmostEqual(snapshot["mrr"], (0.5 + 1 / 11) / 2)

        no_request = Mock(side_effect=AssertionError("completed calls must not be repeated"))
        for name in expected:
            (self.root / name / "metrics.json").unlink()
        replay = run_sweep(self.root, "smoke", self.questions, self.config, no_request, no_request)
        self.assertEqual(replay, metrics)
        no_request.assert_not_called()

    def test_failure_is_not_saved_and_resume_only_issues_missing_calls(self):
        search = Mock(side_effect=[response(2), RuntimeError("/search timed out")])
        with self.assertRaisesRegex(RuntimeError, "smoke-dense-off, question '111'.*timed out"):
            run_sweep(self.root, "smoke", self.questions, self.config, search, lookup)
        arm = self.root / "smoke-dense-off"
        self.assertEqual([row["question_id"] for row in iter_results(arm)], ["102"])
        self.assertFalse((arm / "metrics.json").exists())

        search = Mock(return_value=response())
        run_sweep(self.root, "smoke", self.questions, self.config, search, lookup)
        self.assertEqual(search.call_count, 17)
        self.assertEqual(search.call_args_list[0].args[0]["query"], self.questions[1]["question"])
        self.assertEqual([row["question_id"] for row in iter_results(arm)], ["102", "111", "900"])

        search.reset_mock()
        with self.assertRaisesRegex(ValueError, "incompatible run configuration"):
            run_sweep(self.root, "smoke", self.questions[:1], self.config, search, lookup)
        search.assert_not_called()

    def test_unmapped_hit_and_malformed_payload_are_not_saved_as_misses(self):
        cases = (
            (response(2, 3), {uuid(2): "102"}, "no PMID mapped"),
            (response(2), {uuid(2): None}, "no PMID mapped"),
            ({"detail": "unavailable"}, {}, "chunks array"),
            ({"chunks": [{"document_id": uuid(2), "score": float("nan")}]},
             {}, "non-finite chunk score"),
        )
        for found, pmids, message in cases:
            with self.subTest(message=message):
                with self.assertRaisesRegex(RuntimeError, message):
                    run_sweep(self.root, "bad", self.questions, self.config,
                              lambda _: found, lambda _: pmids)
                arm = self.root / "bad-dense-off"
                self.assertEqual(list(iter_results(arm)), [])
                self.assertFalse((arm / "metrics.json").exists())

    def test_resume_rejects_out_of_set_result(self):
        run_sweep(self.root, "stray", self.questions[:1], self.config,
                  lambda _: response(), lookup)
        path = self.root / "stray-dense-off" / "results.jsonl"
        with path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"question_id": "stray", "response": response()}) + "\n")
        with self.assertRaisesRegex(ValueError, "outside the sweep"):
            run_sweep(self.root, "stray", self.questions[:1], self.config,
                      lambda _: self.fail("must reject the mismatched set"), lookup)

    def test_manifest_validation(self):
        path = self.root / "report.jsonl"
        row = self.questions[0] | {"question": "First\u2028Second?"}
        line = json.dumps(row, ensure_ascii=False) + "\n"
        path.write_text(line, encoding="utf-8")
        self.assertEqual(read_manifest(path)[0], [row])
        path.write_text(line * 2, encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "duplicate question_id"):
            read_manifest(path)
        path.write_text(json.dumps(row | {"held_out": "false"}) + "\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "invalid E01 manifest row"):
            read_manifest(path)


class CliTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.manifests = self.root / "manifests"
        self.manifests.mkdir()
        self.corpus = self.root / "corpus"
        self.runs = self.root / "runs"
        self.manifest = self.manifests / "report.jsonl"
        for name, pmids in (("tune", ("101", "801")), ("report", ("102", "802"))):
            manifest = self.manifests / f"{name}.jsonl"
            rows = [question(pmids[0]), question(pmids[1], held_out=True)]
            manifest.write_text("".join(json.dumps(q) + "\n" for q in rows), encoding="utf-8")
        write_json(self.manifests / "metadata.json", {"seed": 94})
        self.target = isolated_target("http://127.0.0.1:8042", "http://127.0.0.1:8041",
                                      "http://127.0.0.1:8043", "eval_test", 3307, "eval_test")
        self.plan = freeze(self.manifests, self.corpus, True, self.target["python"], lambda _: [])
        self.plan_path = self.corpus / "plan.json"
        self.verification = self.corpus / "verification.json"
        self.report = self.verified_snapshot()
        write_json(self.verification, self.report)
        self.argv = ["retrieval_runner", str(self.manifests), "report", "cli-smoke",
                     "--runs-dir", str(self.runs), "--limit", "1", "--revision", "test",
                     "--corpus-dir", str(self.corpus), "--smoke", "--ai-url", self.target["python"],
                     "--mysql-port", "3307", "--mysql-database", "eval_test", "--disposable"]
        self.env = {"EVAL_MYSQL_USER": "test-reader", "EVAL_MYSQL_PASSWORD": "not-a-real-password"}
        self.enterContext(patch.dict("os.environ", self.env))
        self.resolve = Mock(side_effect=lookup)
        self.mysql = self.enterContext(patch("retrieval_runner.__main__.mysql_lookup",
                                             return_value=nullcontext(self.resolve)))
        self.search = Mock(return_value=response(2))
        self.client = self.enterContext(patch("retrieval_runner.__main__.search_client",
                                              return_value=self.search))

    def verified_snapshot(self, report_document=2):
        rows = {uuid(1): "101", uuid(report_document): "102"}
        documents = {doc: {"pmid": pmid, "source": "pubmed", "status": "indexed", "deleting": False}
                     for doc, pmid in rows.items()}
        return {"format": 1, "scope": self.plan["scope"], "target": self.target,
                "plan_sha256": digest(self.plan_path.read_bytes()),
                **compare_membership(self.plan, documents, dict.fromkeys(rows, 1))}

    def invoke(self, argv=None):
        with patch("sys.argv", self.argv if argv is None else argv), redirect_stdout(io.StringIO()):
            main()

    def assert_rejected(self, message, argv=None, code=1):
        with redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit) as raised:
            self.invoke(argv)
        self.assertEqual(raised.exception.code, code)
        self.assertIn(message, err.getvalue())
        self.search.assert_not_called()
        self.mysql.assert_not_called()
        self.resolve.assert_not_called()

    def test_cli_pins_verified_corpus_and_can_bound_the_smoke(self):
        self.invoke()
        self.assertEqual(self.search.call_count, 6)
        self.mysql.assert_called_once_with(3307, "eval_test", self.env["EVAL_MYSQL_USER"],
                                           self.env["EVAL_MYSQL_PASSWORD"])
        for path in self.runs.iterdir():
            text = (path / "config.json").read_text(encoding="utf-8")
            for value in self.env.values():
                self.assertNotIn(value, text)
            config = json.loads(text)
            self.assertEqual(config["seeds"], {"split": 94})
            flags = config["flags"]
            self.assertEqual(flags["manifest_sha256"], read_manifest(self.manifest)[1])
            self.assertEqual(flags["corpus_scope"], "smoke")
            for key in ("target", "plan_sha256", "expected_pmids_sha256",
                        "actual_pmids_sha256", "document_map_sha256"):
                self.assertEqual(flags[key], self.report[key])
            self.assertEqual([r["question_id"] for r in iter_results(path)], ["102"])
        self.search.reset_mock()
        self.mysql.reset_mock()
        self.invoke()
        self.search.assert_not_called()
        self.mysql.assert_not_called()

    def test_cli_requires_corpus_directory_and_smoke_opt_in(self):
        argv = self.argv.copy()
        pos = argv.index("--corpus-dir")
        argv[pos:pos + 2] = ["--corpus-sha256", self.plan["final_pmids_sha256"]]
        self.assert_rejected("--corpus-dir", argv, code=2)
        self.assert_rejected("verification scope must be pubmedqa",
                             [arg for arg in self.argv if arg != "--smoke"])

    def test_cli_rejects_missing_plan_or_verification(self):
        for path in (self.verification, self.plan_path):
            with self.subTest(path=path.name):
                raw = path.read_bytes()
                path.unlink()
                self.assert_rejected(path.name)
                path.write_bytes(raw)
        self.client.assert_not_called()
        self.assertFalse(self.runs.exists())

    def test_cli_rejects_failed_or_mismatched_verification(self):
        for field, value, message in (
            ("verified", False, "must record successful verification"),
            ("verified", 1, "must record successful verification"),
            ("scope", "pubmedqa", "verification scope must be smoke"),
            ("target", {}, "valid disposable target"),
            ("plan_sha256", "0" * 64, "does not match the frozen plan"),
            ("expected_pmids_sha256", "0" * 64, "PMID membership does not match"),
            ("actual_pmids_sha256", "0" * 64, "PMID membership does not match"),
            ("actual_pmids", ["101", "802"], "PMID membership does not match"),
            ("document_map_sha256", None, "requires a document_map_sha256"),
        ):
            with self.subTest(field=field, value=value):
                write_json(self.verification, self.report | {field: value})
                self.assert_rejected(message)
        self.client.assert_not_called()
        self.assertFalse(self.runs.exists())

    def test_cli_binds_both_manifests_and_live_targets(self):
        for flag, other in (("--ai-url", "http://127.0.0.1:8044"),
                            ("--mysql-port", "3308"), ("--mysql-database", "eval_other")):
            with self.subTest(flag=flag):
                argv = self.argv.copy()
                argv[argv.index(flag) + 1] = other
                self.assert_rejected("target does not match E04 verification", argv)
        for manifest in (self.manifest, self.manifests / "tune.jsonl"):
            with self.subTest(manifest=manifest.name):
                raw = manifest.read_bytes()
                manifest.write_bytes(raw.replace(b"Example question", b"Changed question", 1))
                self.assert_rejected("frozen plan disagrees with its neighbor evidence or manifests")
                manifest.write_bytes(raw)
        self.client.assert_not_called()

    def test_cli_rejects_resume_after_failed_verification_or_changed_uuid_map(self):
        self.invoke()
        for client in (self.search, self.mysql, self.resolve):
            client.reset_mock()
        write_json(self.verification, self.report | {"verified": False})
        self.assert_rejected("must record successful verification")

        rebuilt = self.verified_snapshot(report_document=3)
        self.assertTrue(rebuilt["verified"])
        self.assertNotEqual(rebuilt["document_map_sha256"], self.report["document_map_sha256"])
        self.assertEqual(rebuilt["actual_pmids_sha256"], self.report["actual_pmids_sha256"])
        write_json(self.verification, rebuilt)
        self.assert_rejected("incompatible run configuration")


class ClientTests(unittest.TestCase):
    def test_local_request_retries_transient_failures_then_returns_raw_json(self):
        with patch("retrieval_runner.clients.build_opener") as build, \
                patch("retrieval_runner.clients.sleep") as wait:
            open_url = build.return_value.open
            open_url.side_effect = [HTTPError(None, 503, "", {}, None), URLError("timeout"),
                                    io.BytesIO(json.dumps(response(2)).encode())]
            payload = {"query": "Example?", "retrieval": "sparse", "rerank": False, "top_k": 50}
            result = search_client("http://127.0.0.1:8041")(payload)
            self.assertEqual(result, response(2))
            self.assertEqual(open_url.call_count, 3)
            self.assertEqual([c.args[0] for c in wait.call_args_list], [1, 2])
            for call in open_url.call_args_list:
                req = call.args[0]
                self.assertEqual(req.full_url, "http://127.0.0.1:8041/search")
                self.assertEqual(req.get_method(), "POST")
                self.assertEqual(json.loads(req.data), payload)
                self.assertEqual(call.kwargs["timeout"], 60)
            proxy, redirect = build.call_args.args
            self.assertEqual(proxy.proxies, {})
            self.assertIsNone(redirect.redirect_request())

    def test_client_error_and_redirect_are_not_retried_and_timeout_is_bounded(self):
        for error, attempts, message in ((HTTPError(None, 422, "", {}, None), 1, "HTTP 422"),
                                         (HTTPError(None, 307, "", {}, None), 1, "HTTP 307"),
                                         (TimeoutError(), 3, "after 3 attempts")):
            with self.subTest(message=message), \
                    patch("retrieval_runner.clients.build_opener") as build, \
                    patch("retrieval_runner.clients.sleep"):
                open_url = build.return_value.open
                open_url.side_effect = error
                with self.assertRaisesRegex(RuntimeError, message):
                    search_client("http://127.0.0.1:8041")({})
                self.assertEqual(open_url.call_count, attempts)

    def test_refuses_nonlocal_and_misdirected_http_origins(self):
        for url in ("http://example.org:8041", "http://user@127.0.0.1:8041",
                    "http://127.0.0.1:8041/other", "http://127.0.0.1"):
            with self.subTest(url=url), self.assertRaisesRegex(ValueError, "loopback origin"):
                search_client(url)

    def test_mysql_uses_one_parameterized_select_for_binary_uuid_keys(self):
        connection = Mock()
        cursor = connection.cursor.return_value
        cursor.__enter__ = Mock(return_value=cursor)
        cursor.__exit__ = Mock(return_value=False)
        cursor.fetchall.return_value = [(UUID(uuid(10)).hex.upper(), "102")]
        self.assertEqual(lookup_pmids(connection, [uuid(10), uuid(11)]), {uuid(10): "102"})
        cursor.execute.assert_called_once_with(
            "SELECT HEX(id), pmid FROM documents "
            "WHERE source = 'pubmed' AND status = 'indexed' AND id IN (UNHEX(%s), UNHEX(%s))",
            [UUID(uuid(10)).hex, UUID(uuid(11)).hex],
        )
        self.assertEqual(lookup_pmids(connection, []), {})
        connection.cursor.assert_called_once()
