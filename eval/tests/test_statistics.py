import csv
import json
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import test_experiments
from answer_runner.evidence import export_sheet
from test_answer_runner import abstained, answered, question

STATS = Path(__file__).resolve().parents[1] / "statistics"
with patch.object(sys, "path", [str(STATS), *sys.path]):
    from inference import ACCURACY, answer_scores, bootstrap, interval, mcnemar, retrieval_scores
    from report import faithfulness, sheet_rows


class InferenceTests(unittest.TestCase):
    def test_exact_two_sided_discordance_and_missing(self):
        left = dict(enumerate([1, 1, 1, 1, 1, 0, 1, 0, 1]))
        right = dict(enumerate([0, 0, 0, 0, 0, 1, 1, 0]))
        right[9] = 1
        self.assertEqual(mcnemar(range(11), left, right), {
            "eligible": 11, "paired": 8, "missing_pairs": 3,
            "left_only_correct": 5, "right_only_correct": 1, "p_two_sided": 14 / 64,
        })
        self.assertEqual(mcnemar(left, left, left)["p_two_sided"], 1)
        self.assertIsNone(mcnemar(left, left, {})["p_two_sided"])

    def test_shared_question_draws_and_repeated_ids(self):
        rows = {"a": (question("a"), answered()), "b": (question("b", held_out=True), abstained())}
        arms = {"first": rows, "second": dict(reversed(rows.items()))}
        result = bootstrap(rows, arms, answer_scores, 101, 3)
        self.assertEqual(result["first"], result["second"])
        self.assertEqual(result, bootstrap(["b", "a"], arms, answer_scores, 101, 3))
        metrics = result["first"]
        self.assertEqual(metrics[ACCURACY], {
            "estimate": 0.5, "denominator": 2, "valid_draws": 3, "ci95": [0.025, 0.5],
        })
        self.assertEqual(metrics["macro_f1"]["estimate"], 2 / 9)
        self.assertEqual(metrics["accuracy_answered_only"], {
            "estimate": 1, "denominator": 1, "valid_draws": 2, "ci95": [1, 1],
        })
        self.assertEqual(metrics["abstention_rate"]["estimate"], 0.5)
        for key in ("abstention_precision", "abstention_recall"):
            self.assertEqual(metrics[key]["estimate"], 1)
            self.assertEqual(metrics[key]["denominator"], 1)

    def test_rank_two_and_miss(self):
        rows = {
            "a": {"recall_at": {"1": 0, "3": 1, "5": 1, "10": 1}, "reciprocal_rank": 0.5},
            "b": {"recall_at": {"1": 0, "3": 0, "5": 0, "10": 0}, "reciprocal_rank": 0},
        }
        scores = bootstrap(rows, {"dense": rows}, retrieval_scores, 101, 3)["dense"]
        self.assertEqual(scores["mrr"]["estimate"], 0.25)
        self.assertEqual(scores["mrr"]["ci95"], [0.0125, 0.25])
        self.assertEqual(scores["recall_at_1"]["ci95"], [0, 0])
        for k in (3, 5, 10):
            self.assertEqual(scores[f"recall_at_{k}"]["ci95"], [0.025, 0.5])

    def test_empty_undefined_and_constant(self):
        self.assertEqual(interval([0, 1]), [0.025, 0.975])
        self.assertEqual(interval([0.5]), [0.5, 0.5])
        rows = {"a": (question("a"), abstained())}
        scores = bootstrap(rows, {"rag": rows}, answer_scores, 0, 10)["rag"]
        self.assertIsNone(scores["accuracy_answered_only"]["estimate"])
        self.assertIsNone(scores["abstention_recall"]["ci95"])
        self.assertEqual(scores[ACCURACY]["ci95"], [0, 0])
        empty = bootstrap([], {"dense": {}}, retrieval_scores, 1, 4)
        self.assertEqual(empty["dense"]["mrr"], {
            "estimate": None, "denominator": 0, "valid_draws": 0, "ci95": None,
        })
        with self.assertRaises(ValueError):
            bootstrap([], {}, retrieval_scores, 1, 0)

    def test_findings_resample_whole_answers_and_require_complete_labels(self):
        questions = {qid: question(qid) for qid in "ab"}
        rag = {qid: answered() for qid in questions}
        rag["b"]["key_findings"].pop()
        path = Path(self.enterContext(TemporaryDirectory())) / "labels.csv"
        export_sheet(path, questions, rag, 99)
        rows = sheet_rows(path)

        def score():
            with path.open("w", newline="", encoding="utf-8") as stream:
                csv.writer(stream).writerows(rows)
            return faithfulness(questions, rag, 99, path, 101, 3)

        self.assertIsNone(score()["metrics"])
        rows[1][-1] = "partial"
        self.assertIsNone(score()["metrics"])
        for row in rows[1:]:
            row[-1] = "supported" if row[0] == "a" else "unsupported"
        result = score()
        self.assertEqual(result["sampled_answers"], 2)
        self.assertEqual(result["metrics"]["partial"]["ci95"], [0, 0])
        supported = result["metrics"]["supported"]
        self.assertEqual(supported["denominator"], 3)
        self.assertEqual(supported["estimate"], 2 / 3)
        self.assertAlmostEqual(supported["ci95"][0], 1 / 30)
        self.assertAlmostEqual(supported["ci95"][1], 2 / 3)
        rows[1][-1] = "unknown"
        with self.assertRaisesRegex(ValueError, "supported"):
            score()
        rows.pop()
        with self.assertRaisesRegex(ValueError, "sampled rows"):
            score()


class OfflineReportTests(unittest.TestCase):
    def test_saved_runs_offline_missing_rows_and_config_mismatch(self):
        fixture = test_experiments.ExperimentTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        fixture.run_original_experiment()
        runs = fixture.runs
        args = [sys.executable, str(STATS / "report.py"), str(fixture.inputs), str(runs), "--draws", "20"]
        before = {p: p.read_bytes() for p in runs.rglob("*") if p.is_file()}
        data = subprocess.check_output(args)
        self.assertEqual(data, subprocess.check_output(args))
        self.assertEqual(before, {p: p.read_bytes() for p in runs.rglob("*") if p.is_file()})
        result = json.loads(data)
        self.assertEqual(len(result["mcnemar"]), 61)
        self.assertEqual(result["mcnemar"][0]["paired"], 2)
        self.assertIsNone(result["faithfulness"]["metrics"])
        for arm in result["retrieval"].values():
            self.assertEqual(len(arm), 5)
            for stat in arm.values():
                self.assertEqual(stat["denominator"], 1)
                self.assertEqual(stat["ci95"], [1, 1])
        dense = runs / "report-dense-off"
        (dense / "results.jsonl").write_bytes(b"")
        (runs / "report-answers/no-rag/results.jsonl").write_bytes(b"")
        missing = json.loads(subprocess.check_output(args))["mcnemar"]
        self.assertEqual(missing[0]["missing_pairs"], 2)
        self.assertEqual(missing[1]["missing_pairs"], 1)
        self.assertIsNone(missing[1]["p_two_sided"])
        (dense / "config.json").write_text("{}")
        failed = subprocess.run(args, capture_output=True)
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn(b"configuration", failed.stderr)
        self.assertFalse(failed.stdout)
