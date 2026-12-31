import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from run_storage import RunStorage, iter_results


def result(question_id: str) -> dict:
    return {"question_id": question_id, "response": {"chunks": []}}


class RunStorageTests(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(TemporaryDirectory())
        self.runs = Path(temp) / "runs"
        self.config = {
            "revision": "8213d4d4d268d02dc5148be9079d937e4c5eb9aa",
            "model": "medgemma2:e4b-q4_K_M",
            "split": "report",
            "seeds": {"split": 21, "bootstrap": 96},
            "flags": {"retrieval": "hybrid", "rerank": True, "top_k": 50},
        }

    def test_resume_and_offline_replay_preserve_first_raw_response(self):
        run = RunStorage(self.runs, "hybrid", self.config)
        raw = {"chunks": [{
            "document_id": "6f1c2a9e-4702-4a8f-a650-a61b84d36d5b",
            "chunk_index": 3,
            "text": "Café intake was recorded.\nNo dropouts.",
            "page": None,
            "section": "Abstract",
            "score": 0.87,
        }]}
        first = {"question_id": "00123", "response": raw}
        self.assertTrue(run.append_result(first))
        reordered = dict(reversed(list(self.config.items())))
        run = RunStorage(self.runs, "hybrid", reordered)
        self.assertTrue(run.is_completed("00123"))
        self.assertFalse(run.is_completed("123"))
        self.assertFalse(run.append_result(result("00123")))
        second = result("123")
        self.assertTrue(run.append_result(second))
        rows = list(iter_results(self.runs / "hybrid"))
        self.assertEqual(rows, [first, second])
        metrics = {"questions": len(rows)}
        run.write_metrics(metrics)
        self.assertEqual(json.loads((run.path / "config.json").read_bytes()), self.config)
        self.assertEqual(json.loads((run.path / "metrics.json").read_bytes()), metrics)

    def test_torn_tail_is_not_replayed_and_is_retried_on_resume(self):
        for name, tail in {
            "partial": b'{"question_id":"456","response":{"text":"\xc3',
            "no_newline": json.dumps(result("456")).encode("utf-8"),
        }.items():
            with self.subTest(name=name):
                run = RunStorage(self.runs, name, self.config)
                run.append_result(result("123"))
                log = run.path / "results.jsonl"
                committed = log.read_bytes()
                log.write_bytes(committed + tail)
                self.assertEqual(list(iter_results(run.path)), [result("123")])
                self.assertEqual(log.read_bytes(), committed + tail)
                run = RunStorage(self.runs, name, self.config)
                self.assertEqual(log.read_bytes(), committed)
                self.assertFalse(run.is_completed("456"))
                self.assertTrue(run.append_result(result("456")))
                self.assertEqual(list(iter_results(run.path)), [result("123"), result("456")])

    def test_changed_configuration_fails_before_repairing_log(self):
        run = RunStorage(self.runs, "hybrid", self.config)
        log = run.path / "results.jsonl"
        log.write_bytes(b'{"torn":')
        for field, changed in {
            "revision": "other-revision",
            "model": "other-model",
            "split": "tune",
            "seeds": {"split": 21, "bootstrap": 97},
            "flags": dict(self.config["flags"], rerank=1),
        }.items():
            with self.subTest(field=field):
                with self.assertRaisesRegex(ValueError, "incompatible run configuration"):
                    RunStorage(self.runs, "hybrid", dict(self.config, **{field: changed}))
                self.assertEqual(log.read_bytes(), b'{"torn":')

    def test_corrupt_committed_lines_fail_without_discarding_results(self):
        for name, line, error in [
            ("malformed", b'{"broken":\n', "invalid UTF-8 JSON"),
            ("duplicate", json.dumps(result("123")).encode() + b"\n", "duplicate question_id"),
        ]:
            with self.subTest(name=name):
                run = RunStorage(self.runs, name, self.config)
                run.append_result(result("123"))
                log = run.path / "results.jsonl"
                damaged = log.read_bytes() + line + b'{"incomplete":'
                log.write_bytes(damaged)
                with self.assertRaisesRegex(ValueError, f"line 2: {error}"):
                    list(iter_results(run.path))
                with self.assertRaisesRegex(ValueError, f"line 2: {error}"):
                    RunStorage(self.runs, name, self.config)
                self.assertEqual(log.read_bytes(), damaged)

    def test_interrupted_config_creation_can_restart_but_orphan_log_cannot(self):
        pending = self.runs / "pending"
        pending.mkdir(parents=True)
        (pending / "config.json.tmp").write_bytes(b'{"torn":')
        run = RunStorage(self.runs, "pending", self.config)
        self.assertTrue(run.append_result(result("123")))
        (pending / "config.json").unlink()
        with self.assertRaisesRegex(ValueError, "artifacts but no config.json"):
            RunStorage(self.runs, "pending", self.config)
        self.assertEqual(list(iter_results(pending)), [result("123")])

    def test_interrupted_metrics_replace_leaves_last_snapshot_readable(self):
        run = RunStorage(self.runs, "hybrid", self.config)
        run.write_metrics({"questions": 0})
        temporary = run.path / "metrics.json.tmp"
        temporary.write_bytes(b'{"questions":')
        metrics = run.path / "metrics.json"
        self.assertEqual(json.loads(metrics.read_bytes()), {"questions": 0})
        run = RunStorage(self.runs, "hybrid", self.config)
        run.append_result(result("123"))
        run.write_metrics({"questions": 1})
        self.assertEqual(json.loads(metrics.read_bytes()), {"questions": 1})
        self.assertFalse(temporary.exists())

    def test_metrics_without_results_do_not_start_a_new_log(self):
        run = RunStorage(self.runs, "hybrid", self.config)
        run.append_result(result("123"))
        run.write_metrics({"questions": 1})
        log = run.path / "results.jsonl"
        log.unlink()
        with self.assertRaisesRegex(ValueError, "metrics.json but no results.jsonl"):
            RunStorage(self.runs, "hybrid", self.config)
        self.assertFalse(log.exists())

    def test_invalid_new_input_does_not_write_results_or_escape_runs(self):
        with self.assertRaisesRegex(ValueError, "run_id"):
            RunStorage(self.runs, "../outside", self.config)
        self.assertFalse(self.runs.exists())
        with self.assertRaisesRegex(ValueError, "config requires"):
            RunStorage(self.runs, "hybrid", {"split": "report"})
        self.assertFalse(self.runs.exists())
        run = RunStorage(self.runs, "hybrid", self.config)
        with self.assertRaisesRegex(ValueError, "question_id"):
            run.append_result({"question_id": 123, "response": {"chunks": []}})
        self.assertEqual((run.path / "results.jsonl").read_bytes(), b"")
