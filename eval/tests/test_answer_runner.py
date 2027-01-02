import csv
import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch
from uuid import UUID

from answer_runner.__main__ import main
from answer_runner.evidence import cited_findings, export_sheet
from answer_runner.metrics import score_arm
from answer_runner.runner import RequestError, replay_pair, request_json
from corpus import compare_membership, digest, freeze, write_json
from corpus.live import isolated_target
from run_storage import iter_results

MODEL = "medgemma2:e4b-q4_K_M"
DOC_ID = "6f1c2a9e-4702-4a8f-a650-a61b84d36d5b"
TEXT = 'The café questionnaire said "daily".\n\nFollow-up was monthly.'


def question(qid, decision="yes", held_out=False):
    return {
        "question_id": qid, "question": f"Question {qid}?", "gold_pmid": qid,
        "decision": decision, "held_out": held_out,
    }


def chunk(index, text):
    return {
        "document_id": DOC_ID, "chunk_index": index, "text": text,
        "page": None, "section": "Abstract", "score": 0.85,
    }


def answered(decision="yes", rag=True):
    return {
        "abstained": False, "decision": decision,
        "answer": "Records were reviewed [2][1]." if rag else "Records were reviewed.",
        "key_findings": [
            {"text": "Follow-up was monthly.", "citations": [2] if rag else []},
            {"text": "Records were reviewed.", "citations": [1, 2] if rag else []},
        ],
        "citations": [
            {"marker": 1, "document_id": DOC_ID, "chunk_index": 5},
            {"marker": 2, "document_id": DOC_ID, "chunk_index": 3},
        ] if rag else [],
        "chunks": [chunk(3, TEXT), chunk(5, "Monthly records were reviewed.")] if rag else [],
    }


def abstained(chunks=()):
    return {
        "abstained": True, "decision": None, "reason": "insufficient_evidence",
        "answer": None, "key_findings": [], "citations": [], "chunks": list(chunks),
    }


def http_response(status, body):
    response = MagicMock()
    response.__enter__.return_value = response
    response.status = status
    response.read.return_value = body if isinstance(body, bytes) else json.dumps(body).encode()
    return response


class RunnerTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.manifests = self.root / "manifests"
        self.manifests.mkdir()
        self.corpus = self.root / "corpus"
        self.verification = self.corpus / "verification.json"
        self.target = isolated_target("http://127.0.0.1:8041", "http://127.0.0.1:8040",
                                      "http://127.0.0.1:8042", "eval_test", 3307, "eval_test")
        self.runs = self.root / "runs"
        self.pair = self.runs / "example"
        self.common = [str(self.manifests), "example", "--runs-dir", str(self.runs)]
        self.run_args = [
            "run", *self.common, "--revision", "fixture-rev", "--model", MODEL,
            "--corpus-dir", str(self.corpus), "--smoke",
            "--corpus-id", "fixture-corpus", "--cutoff", "0.25", "--port", "8040",
        ]
        self.http = self.enterContext(patch("answer_runner.runner.HTTPConnection"))
        self.connection = self.http.return_value
        self.healthy = {"ollama_model": MODEL, "ollama_model_ready": True}

    def manifest(self, rows=None, split="report"):
        other = "report" if split == "tune" else "tune"
        for name, questions in (
            (other, [question("201"), question("202", held_out=True)]),
            (split, rows or [question("101"), question("102", held_out=True)]),
        ):
            path = self.manifests / f"{name}.jsonl"
            path.write_text("".join(json.dumps(row) + "\n" for row in questions), encoding="utf-8")
        self.plan = freeze(self.manifests, self.corpus, True, self.target["python"], lambda _: [])
        self.verify()
        return self.manifests / f"{split}.jsonl"

    def verify(self, first_doc=DOC_ID):
        start = UUID(first_doc).int
        docs = {
            str(UUID(int=start + i)): {
                "pmid": pmid, "source": "pubmed", "status": "indexed", "deleting": False,
            }
            for i, pmid in enumerate(self.plan["final_pmids"])
        }
        self.report = {
            "format": 1, "scope": "smoke", "target": self.target,
            "plan_sha256": digest((self.corpus / "plan.json").read_bytes()),
            **compare_membership(self.plan, docs, dict.fromkeys(docs, 2)),
        }
        write_json(self.verification, self.report)

    def invoke(self, args):
        output, errors = io.StringIO(), io.StringIO()
        with redirect_stdout(output), redirect_stderr(errors):
            try:
                code = main(args)
            except SystemExit as exc:
                code = exc.code
        return code, output.getvalue(), errors.getvalue()

    def wire_calls(self):
        result = []
        for call in self.connection.request.call_args_list:
            method, path = call.args
            body = call.kwargs["body"]
            if body is not None:
                self.assertEqual(call.kwargs["headers"], {"Content-Type": "application/json"})
            result.append((method, path, json.loads(body) if body is not None else None))
        return result

    def test_cli_pairs_requests_retries_errors_and_exports_offline(self):
        self.manifest([question("101"), question("102", "no", True), question("103", "maybe")])
        evidence = answered()
        invalid = answered("maybe")
        invalid["citations"][1]["chunk_index"] = 77
        self.connection.getresponse.side_effect = [
            http_response(200, self.healthy),
            http_response(200, evidence), http_response(503, {"detail": "Ollama unavailable"}),
            http_response(200, abstained([chunk(3, TEXT)])), http_response(200, answered("no", False)),
            http_response(200, invalid), TimeoutError(),
        ]
        code, output, errors = self.invoke(self.run_args)
        self.assertEqual(code, 2)
        for diagnostic in ("HTTP 503: Ollama unavailable", "does not resolve", "TimeoutError"):
            self.assertIn(diagnostic, errors)
        metrics = json.loads(output)
        self.assertEqual(metrics["paired_count"], 1)
        self.assertEqual(metrics["arms"]["rag"]["abstention_count"], 1)
        self.assertEqual(metrics["arms"]["rag"]["missing_response_count"], 1)
        self.assertEqual(metrics["arms"]["no-rag"]["abstention_count"], 0)
        self.assertEqual(metrics["arms"]["no-rag"]["missing_response_count"], 2)
        self.assertEqual(json.loads((self.pair / "rag" / "metrics.json").read_bytes()),
                         metrics["arms"]["rag"])
        expected = [
            ("POST", "/answer", {
                "question": f"Question {qid}?", "top_k": 8,
                "decision": True, "use_retrieval": enabled,
            })
            for qid in ("101", "102", "103") for enabled in (True, False)
        ]
        self.assertEqual(self.wire_calls(), [("GET", "/health", None), *expected])
        self.assertTrue(all(call.args[:2] == ("127.0.0.1", 8040) for call in self.http.call_args_list))
        configs = [json.loads((self.pair / arm / "config.json").read_bytes())
                   for arm in ("rag", "no-rag")]
        for config, enabled in zip(configs, (True, False)):
            self.assertIs(config["flags"].pop("use_retrieval"), enabled)
            self.assertEqual(config["model"], MODEL)
            self.assertEqual(config["flags"]["temperature"], 0)
            for key in ("target", "plan_sha256", "document_map_sha256", "actual_pmids_sha256"):
                self.assertEqual(config["flags"][key], self.report[key])
            self.assertEqual(config["flags"]["corpus_scope"], "smoke")
            self.assertEqual(config["seeds"]["generation"], 42)
        self.assertEqual(*configs)
        paths = self.pair / "rag"
        rows = list(iter_results(paths))
        self.assertEqual([(row["question_id"], row["response"]) for row in rows],
                         [("101", evidence), ("102", abstained([chunk(3, TEXT)]))])
        self.assertGreaterEqual(rows[0]["elapsed_seconds"], 0)

        sheet = self.root / "labels.csv"
        replay_args = ["replay", *self.common, "--label-sheet", str(sheet)]
        self.http.reset_mock()
        self.assertEqual(self.invoke(replay_args)[0], 1)
        self.assertFalse(sheet.exists())
        self.http.assert_not_called()

        self.connection.getresponse.side_effect = [
            http_response(200, self.healthy), http_response(200, answered(rag=False)),
            http_response(200, answered("maybe")), http_response(200, answered("maybe", False)),
        ]
        code, output, errors = self.invoke(self.run_args)
        self.assertEqual((code, errors), (0, ""))
        self.assertEqual(self.wire_calls(), [("GET", "/health", None), expected[1], *expected[4:]])
        self.assertEqual(list(iter_results(paths))[:2], rows)
        self.assertEqual(json.loads(output), replay_pair(self.manifests, self.pair)[0])

        self.http.reset_mock()
        self.assertEqual(self.invoke(self.run_args)[0], 0)
        self.assertEqual(self.invoke(replay_args)[0], 0)
        self.http.assert_not_called()
        with sheet.open(encoding="utf-8", newline="") as stream:
            findings = list(csv.DictReader(stream))
        self.assertEqual({row["question_id"] for row in findings}, {"101", "103"})
        self.assertEqual(len(findings), 4)
        for row in findings:
            refs = json.loads(row["cited_chunks"])
            self.assertEqual(refs[-1], {"marker": 2, "chunk": evidence["chunks"][0]})
            self.assertEqual(row["label"], "")
        sheet.write_text("already labeled", encoding="utf-8")
        self.assertEqual(self.invoke(replay_args)[0], 1)
        self.assertEqual(sheet.read_text(encoding="utf-8"), "already labeled")

    def test_requires_matching_successful_verification_before_storage_or_http(self):
        self.manifest()
        self.verification.unlink()
        self.assertEqual(self.invoke(self.run_args)[0], 1)
        for changes, message in (
            ({"verified": False}, "successful verification"),
            ({"plan_sha256": "0" * 64}, "frozen plan"),
            ({"actual_pmids": []}, "membership"),
            ({"document_map_sha256": None}, "document_map_sha256"),
            ({"target": dict(self.target, python="http://127.0.0.1:8050")}, "Python target"),
        ):
            with self.subTest(message=message):
                write_json(self.verification, self.report | changes)
                code, _, error = self.invoke(self.run_args)
                self.assertEqual(code, 1)
                self.assertIn(message, error)
        write_json(self.verification, self.report)
        full = self.run_args.copy()
        full.remove("--smoke")
        self.assertIn("scope must be pubmedqa", self.invoke(full)[2])
        tune = self.manifests / "tune.jsonl"
        tune.write_bytes(tune.read_bytes().replace(b"Question", b"Changed"))
        self.assertIn("frozen plan disagrees", self.invoke(self.run_args)[2])
        self.assertFalse(self.runs.exists())
        self.http.assert_not_called()

    def test_resume_rechecks_verification_and_rejects_rebuilt_document_map(self):
        self.manifest()
        self.connection.getresponse.side_effect = [
            http_response(200, self.healthy), http_response(200, answered()), KeyboardInterrupt(),
        ]
        with self.assertRaises(KeyboardInterrupt):
            self.invoke(self.run_args)
        self.http.reset_mock()
        write_json(self.verification, dict(self.report, verified=False))
        self.assertIn("successful verification", self.invoke(self.run_args)[2])
        self.verify(first_doc="6f1c2a9e-4702-4a8f-a650-a61b84d36d5c")
        self.assertTrue(self.report["verified"])
        self.assertIn("incompatible run configuration", self.invoke(self.run_args)[2])
        self.http.assert_not_called()
        self.assertEqual(len(list(iter_results(self.pair / "rag"))), 1)

    def test_replay_rejects_pairs_without_recorded_document_map(self):
        self.manifest()
        self.connection.getresponse.side_effect = [
            http_response(200, self.healthy), http_response(200, answered()),
            http_response(200, answered(rag=False)),
            http_response(200, abstained()), http_response(200, answered(rag=False)),
        ]
        self.assertEqual(self.invoke(self.run_args)[0], 0)
        for arm in ("rag", "no-rag"):
            path = self.pair / arm / "config.json"
            config = json.loads(path.read_bytes())
            del config["flags"]["document_map_sha256"]
            write_json(path, config)
        with self.assertRaisesRegex(ValueError, "E04 document map"):
            replay_pair(self.manifests, self.pair)

    def test_invalid_markers_are_missing_live_and_block_resume_replay_and_export(self):
        self.manifest()
        malformed = answered()
        malformed.update(answer="Claim [1] [2,3]", citations=malformed["citations"][:1],
                         key_findings=[{"text": "Claim", "citations": [1]}])
        conflict = answered()
        conflict["key_findings"] = [{"text": "Claim [2]", "citations": [1]}]
        baseline = http_response(200, answered(rag=False))
        self.connection.getresponse.side_effect = [
            http_response(200, self.healthy), http_response(200, malformed), baseline,
            http_response(200, conflict), baseline,
        ]
        code, output, error = self.invoke(self.run_args)
        self.assertEqual(code, 2)
        self.assertIn("malformed inline", error)
        self.assertIn("conflict", error)
        rag = json.loads(output)["arms"]["rag"]
        self.assertEqual(rag["missing_response_count"], 2)
        self.assertEqual(rag["abstention_count"], 0)
        self.assertEqual(list(iter_results(self.pair / "rag")), [])

        self.http.reset_mock()
        sheet = self.root / "labels.csv"
        replay = ["replay", *self.common]
        for response, message in ((malformed, "malformed inline"), (conflict, "conflict")):
            rows = [{"question_id": "101", "response": response},
                    {"question_id": "102", "response": abstained()}]
            path = self.pair / "rag" / "results.jsonl"
            path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
            for args in (self.run_args, replay, [*replay, "--label-sheet", str(sheet)]):
                with self.subTest(message=message, args=args):
                    code, _, error = self.invoke(args)
                    self.assertEqual(code, 1)
                    self.assertIn(message, error)
                    self.assertFalse(sheet.exists())
        self.http.assert_not_called()

    def test_interrupt_after_first_arm_recovers_torn_baseline_row(self):
        self.manifest()
        self.connection.getresponse.side_effect = [
            http_response(200, self.healthy), http_response(200, answered()), KeyboardInterrupt(),
        ]
        with self.assertRaises(KeyboardInterrupt):
            self.invoke(self.run_args)
        baseline = self.pair / "no-rag" / "results.jsonl"
        baseline.write_bytes(b'{"question_id":"101"')

        self.http.reset_mock()
        self.connection.getresponse.side_effect = [
            http_response(200, self.healthy), http_response(200, abstained()),
            http_response(200, abstained()), http_response(200, answered(rag=False)),
        ]
        self.assertEqual(self.invoke(self.run_args)[0], 0)
        requests = self.wire_calls()
        self.assertEqual(len(requests), 4)
        self.assertIs(requests[1][2]["use_retrieval"], False)
        self.assertEqual(list(iter_results(baseline.parent))[0]["response"], abstained())

    def test_configuration_and_manifest_changes_are_rejected_before_requests(self):
        path = self.manifest()
        self.connection.getresponse.side_effect = [
            http_response(200, self.healthy), http_response(200, answered()),
            http_response(200, answered(rag=False)),
            http_response(200, abstained()), http_response(200, answered(rag=False)),
        ]
        self.assertEqual(self.invoke(self.run_args)[0], 0)
        self.http.reset_mock()
        code, _, error = self.invoke([*self.run_args, "--cutoff", "0.75"])
        self.assertEqual(code, 1)
        self.assertIn("incompatible run configuration", error)
        path.write_bytes(path.read_bytes().replace(b"Question", b"Changed"))
        self.assertEqual(self.invoke(self.run_args)[0], 1)
        with self.assertRaisesRegex(ValueError, "manifest does not match"):
            replay_pair(self.manifests, self.pair)
        self.http.assert_not_called()

    def test_tune_cannot_export_and_model_mismatch_cannot_run(self):
        self.manifest(split="tune")
        args = [*self.run_args, "--split", "tune"]
        self.connection.getresponse.return_value = http_response(
            200, dict(self.healthy, ollama_model="different"),
        )
        code, _, error = self.invoke(args)
        self.assertEqual(code, 1)
        self.assertIn("model does not match", error)
        self.assertEqual(self.wire_calls(), [("GET", "/health", None)])
        self.assertEqual(list(iter_results(self.pair / "rag")), [])
        self.connection.getresponse.side_effect = [
            http_response(200, self.healthy), http_response(200, answered()),
            http_response(200, answered(rag=False)),
            http_response(200, abstained()), http_response(200, answered(rag=False)),
        ]
        self.assertEqual(self.invoke(args)[0], 0)
        labels = self.root / "labels.csv"
        code, _, error = self.invoke(["replay", *self.common, "--label-sheet", str(labels)])
        self.assertEqual(code, 1)
        self.assertIn("complete report pair", error)
        self.assertFalse(labels.exists())

    def test_request_refuses_redirect_and_malformed_json(self):
        for status, body, message in [
            (307, b"", "HTTP 307"), (200, b'{"decision":', "invalid UTF-8 JSON"),
            (200, b'{"score":1e999}', "invalid UTF-8 JSON"), (200, [], "expected a JSON object"),
        ]:
            with self.subTest(status=status, body=body):
                self.http.reset_mock()
                self.connection.getresponse.return_value = http_response(status, body)
                with self.assertRaisesRegex(RequestError, message):
                    request_json(8040, 5, "/answer", {})
                self.assertEqual(len(self.wire_calls()), 1)
                self.connection.close.assert_called_once()


class ScoreAndEvidenceTests(unittest.TestCase):
    def test_metrics_class_and_abstention_denominators(self):
        questions = {str(i): question(str(i), gold, held) for i, (gold, held) in enumerate([
            ("yes", False), ("no", False), ("no", True), ("maybe", False),
            ("maybe", True), ("maybe", True), ("yes", False),
        ])}
        responses = {
            "0": answered(), "1": answered(), "2": abstained(), "3": abstained(),
            "4": answered("maybe"), "6": answered("no"),
        }
        scores = score_arm(questions, responses)
        self.assertEqual(scores["missing_response_count"], 1)
        self.assertEqual(scores["accuracy_abstention_wrong"], 2/6)
        self.assertEqual(scores["accuracy_answered_only"], 2/4)
        self.assertAlmostEqual(scores["macro_f1"], (2/4 + 0 + 2/3)/3)
        self.assertEqual(scores["abstention_rate"], 2/6)
        self.assertEqual(scores["abstention_precision"], 1/2)
        self.assertEqual(scores["abstention_recall"], 1/2)

    def test_empty_denominators_and_all_abstained(self):
        questions = {"1": question("1")}
        empty = score_arm(questions, {})
        self.assertIsNone(empty["macro_f1"])
        self.assertIsNone(empty["accuracy_abstention_wrong"])
        self.assertIsNone(empty["abstention_rate"])
        self.assertIsNone(empty["abstention_precision"])
        self.assertIsNone(empty["abstention_recall"])
        scores = score_arm(questions, {"1": abstained()})
        self.assertEqual(scores["accuracy_abstention_wrong"], 0)
        self.assertIsNone(scores["accuracy_answered_only"])
        self.assertEqual(scores["macro_f1"], 0)
        self.assertIsNone(scores["abstention_recall"])

    def test_malformed_evidence_cannot_be_scored_or_used_for_labeling(self):
        raw = answered()
        for response, enabled, message in [
            (dict(raw, decision=None), True, "valid decision"),
            (dict(raw, abstained=0), True, "boolean abstained"),
            (dict(raw, chunks=raw["chunks"] * 2), True, "duplicate chunk identity"),
            (dict(raw, answer="Unsupported marker [3]."), True, "inline evidence markers"),
            (dict(raw, key_findings=[{"text": "Claim", "citations": [True]}]), True, "finding citations"),
            (dict(raw, key_findings=[{"text": "Claim", "citations": []}]), True, "finding citations"),
            (dict(raw, answer="Claim [1] [02]"), True, "malformed inline"),
            (dict(raw, key_findings=[{"text": "Claim [1,2]", "citations": [1, 2]}]), True, "malformed inline"),
            (dict(answered(rag=False), answer="Claim [2,3]"), False, "malformed inline"),
            (raw, False, "no-RAG response included evidence"),
            (dict(abstained(), decision="yes"), True, "inconsistent abstention"),
        ]:
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                cited_findings(response, enabled)

    def test_sheet_samples_answers_by_seed_before_expanding_findings(self):
        questions = {str(i): question(str(i)) for i in range(1, 65)}
        for row in questions.values():
            row["question"] = "=1+1"
        responses = {qid: answered() if int(qid) <= 60 else abstained() for qid in questions}
        with TemporaryDirectory() as temp:
            first, reordered, different = (Path(temp) / name for name in ("a.csv", "b.csv", "c.csv"))
            self.assertEqual(export_sheet(first, questions, responses, 99), 50)
            self.assertEqual(export_sheet(reordered, questions, dict(reversed(responses.items())), 99), 50)
            self.assertEqual(export_sheet(different, questions, responses, 100), 50)
            self.assertEqual(first.read_bytes(), reordered.read_bytes())
            with first.open(encoding="utf-8", newline="") as left, different.open(
                encoding="utf-8", newline="",
            ) as right:
                rows = list(csv.DictReader(left))
                changed = {row["question_id"] for row in csv.DictReader(right)}
        ids = {row["question_id"] for row in rows}
        self.assertNotEqual(ids, changed)
        self.assertEqual(len(ids), 50)
        self.assertEqual(len(rows), 100)
        self.assertTrue(all(int(qid) <= 60 for qid in ids))
        self.assertTrue(all(row["question"] == "'=1+1" for row in rows))
