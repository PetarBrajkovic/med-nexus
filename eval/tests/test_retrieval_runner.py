import io
import json
import tempfile
import unittest
from contextlib import nullcontext, redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError
from uuid import UUID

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
            "seeds": {"split": 94}, "flags": {"corpus_sha256": "test-corpus"},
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

    def test_cli_reads_e01_directory_and_can_bound_the_smoke(self):
        (self.root / "metadata.json").write_text('{"seed":94}', encoding="utf-8")
        manifest = self.root / "report.jsonl"
        manifest.write_text("".join(json.dumps(q) + "\n" for q in self.questions), encoding="utf-8")
        runs = self.root / "runs"
        argv = ["retrieval_runner", str(self.root), "report", "cli-smoke",
                "--runs-dir", str(runs), "--limit", "1", "--revision", "test",
                "--corpus-sha256", "0" * 64, "--ai-url", "http://127.0.0.1:8041",
                "--mysql-port", "3307", "--mysql-database", "disposable", "--disposable"]
        env = {"EVAL_MYSQL_USER": "test-reader", "EVAL_MYSQL_PASSWORD": "not-a-real-password"}
        search = Mock(return_value=response(2))
        with patch("sys.argv", argv), patch.dict("os.environ", env), \
                patch("retrieval_runner.__main__.mysql_lookup", return_value=nullcontext(lookup)), \
                patch("retrieval_runner.__main__.search_client", return_value=search), \
                redirect_stdout(io.StringIO()):
            main()
        self.assertEqual(search.call_count, 6)
        config_path = runs / "cli-smoke-dense-off" / "config.json"
        text = config_path.read_text(encoding="utf-8")
        self.assertNotIn(env["EVAL_MYSQL_USER"], text)
        self.assertNotIn(env["EVAL_MYSQL_PASSWORD"], text)
        config = json.loads(text)
        self.assertEqual(config["seeds"], {"split": 94})
        self.assertEqual(config["flags"]["manifest_sha256"], read_manifest(manifest)[1])
        self.assertEqual([r["question_id"] for r in iter_results(config_path.parent)], ["102"])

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
