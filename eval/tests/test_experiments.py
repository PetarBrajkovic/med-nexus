import io
import json
import math
import os
import unittest
from contextlib import nullcontext, redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import corpus
from corpus.live import isolated_target
from experiments import MODEL, freeze, protocol, select_cutoff
from experiments.__main__ import main
from test_answer_runner import DOC_ID, answered, chunk, question


class CalibrationTests(unittest.TestCase):
    def test_strict_boundary_empty_hits_and_f1_tie(self):
        scores = {"1": None, "2": 1, "3": 1, "4": 2}
        result = select_cutoff(scores, {"1", "4"})
        self.assertEqual(result["f1"], 2 / 3)
        self.assertEqual(result["cutoff"], 1)
        self.assertEqual(result["abstentions"], 1)
        self.assertEqual(select_cutoff({"1": 2, "2": 2}, {"2"})["cutoff"], math.nextafter(2, math.inf))
        for value in (None, math.nan, math.inf):
            with self.assertRaises(ValueError):
                select_cutoff({"1": value, "2": None}, {"2"})


class ExperimentTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.multiple(corpus, SPLIT_SIZE=2, HELD_OUT_PER_SPLIT=1))
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.inputs = self.root / "inputs"
        self.inputs.mkdir()
        self.runs = self.root / "runs"
        self.e04 = self.root / "e04"
        for split, ids in (("tune", ("1", "2")), ("report", ("3", "4"))):
            rows = [question(ids[0]), question(ids[1], held_out=True)]
            (self.inputs / f"{split}.jsonl").write_text("".join(json.dumps(q) + "\n" for q in rows))
        corpus.write_json(self.inputs / "metadata.json", {"seed": 94})
        target = isolated_target("http://127.0.0.1:8001", "http://127.0.0.1:8002",
                                 "http://127.0.0.1:8003", "eval_test", 3307, "eval_test")
        plan = corpus.freeze(self.inputs, self.e04, False, target["python"], lambda _: [])
        docs = {doc: {"pmid": pmid, "source": "pubmed", "status": "indexed", "deleting": False}
                for doc, pmid in (("other", "1"), (DOC_ID, "3"))}
        corpus.write_json(self.e04 / "verification.json", {
            "format": 1, "scope": "pubmedqa", "target": target,
            "plan_sha256": corpus.digest((self.e04 / "plan.json").read_bytes()),
            **corpus.compare_membership(plan, docs, dict.fromkeys(docs, 1)),
        })
        self.config = protocol(self.inputs, self.e04, "rev", "digest")
        self.hit = {"chunks": [chunk(0, "Example.")]}

    def test_eligible_corpus_only_drops_declared_distractor(self):
        from experiments.eligible import UNAVAILABLE, eligible_plan

        inputs = corpus.read_manifests(self.inputs, False)
        links = {seed: [UNAVAILABLE, "5"] for seed in inputs["seeds"]}
        original = corpus.build_plan(inputs, links)
        plan = eligible_plan(inputs, original)
        self.assertEqual(plan["final_pmids"], ["1", "3", "5"])
        self.assertIn(UNAVAILABLE, original["final_pmids"])
        with self.assertRaises(ValueError):
            eligible_plan(inputs, plan)
        with self.assertRaises(ValueError):
            eligible_plan(dict(inputs, seeds=[UNAVAILABLE]), original)

    def test_tune_resume_and_freeze_integrity(self):
        search = Mock(side_effect=[self.hit, RuntimeError(), {"chunks": []}])
        with self.assertRaises(RuntimeError):
            freeze(self.inputs, self.runs, self.config, search)
        self.assertFalse((self.runs / "frozen.json").exists())
        result = freeze(self.inputs, self.runs, self.config, search)
        self.assertEqual(result["cutoff"], 0.85)
        self.assertEqual(result["f1"], 1)
        self.assertEqual([c.args[0]["query"] for c in search.call_args_list],
                         ["Question 1?", "Question 2?", "Question 2?"])
        self.assertEqual(search.call_args.args[0]["top_k"], 8)
        self.assertEqual(freeze(self.inputs, self.runs, self.config), result)
        with self.assertRaisesRegex(ValueError, "protocol changed"):
            freeze(self.inputs, self.runs, dict(self.config, revision="new"))
        corpus.write_json(self.runs / "frozen.json", {})
        with self.assertRaisesRegex(ValueError, "experiment changed"):
            freeze(self.inputs, self.runs, self.config)

    def test_changed_membership_and_missing_tune_rows_block_report(self):
        freeze(self.inputs, self.runs, self.config, lambda _: self.hit)
        (self.runs / "tune/results.jsonl").write_bytes(b"")
        with self.assertRaisesRegex(ValueError, "coverage"):
            freeze(self.inputs, self.runs, self.config)
        path = self.e04 / "verification.json"
        report = json.loads(path.read_bytes())
        report["actual_pmids"].append("4")
        corpus.write_json(path, report)
        with self.assertRaisesRegex(ValueError, "membership"):
            protocol(self.inputs, self.e04, "rev", "digest")

    def invoke(self, phase, *extra):
        argv = ["experiments", phase, *map(str, (self.inputs, self.e04, self.runs)),
                "--revision", "rev", "--model-digest", "digest", "--verified-exclusive", *extra]
        with patch("sys.argv", argv), redirect_stdout(io.StringIO()):
            self.assertEqual(main(), 0)

    def run_original_experiment(self):
        with self.assertRaisesRegex(ValueError, "before report"):
            freeze(self.inputs, self.runs, self.config)
        search = Mock(side_effect=[self.hit, {"chunks": []}] + [self.hit] * 12)
        self.enterContext(patch("experiments.__main__.search_client", return_value=search))
        self.enterContext(patch.dict(os.environ, EVAL_MYSQL_USER="reader", EVAL_MYSQL_PASSWORD="test"))
        lookup = nullcontext(lambda ids: {DOC_ID: "3"})
        self.enterContext(patch("experiments.__main__.mysql_lookup", return_value=lookup))
        self.invoke("tune")
        self.invoke("retrieval")
        health = {"ollama_model_ready": True, "ollama_model": MODEL}
        with patch("answer_runner.runner.request_json", side_effect=[health] + [answered(), answered(rag=False)] * 2):
            self.invoke("answers", "--service-cutoff", "0.85")
        return search

    def test_all_arms_offline_replay_and_sheet(self):
        search = self.run_original_experiment()
        self.invoke("answers", "--service-cutoff", "0.85")
        sheet = self.runs / "labels.csv"
        self.invoke("replay", "--sheet", str(sheet))
        self.assertTrue(sheet.is_file())
        summary = self.runs / "summary.json"
        saved = summary.read_bytes()
        self.assertEqual(json.loads(saved)["answers"]["paired_count"], 2)
        self.assertEqual(len(json.loads(saved)["retrieval"]), 6)
        self.invoke("replay")
        self.assertEqual(saved, summary.read_bytes())
        self.assertEqual(search.call_count, 14)

    def test_revised_rag_keeps_only_original_baseline_and_pins_both_services(self):
        import shutil

        self.run_original_experiment()
        pair = self.runs / "report-answers-v2"
        original = self.runs / "report-answers" / "no-rag"
        shutil.copytree(original, pair / "no-rag")
        baseline = pair / "no-rag" / "results.jsonl"
        prefix = baseline.read_bytes().splitlines(keepends=True)[0]
        baseline.write_bytes(prefix)
        revision = ["--rag-revision", "fix"]
        flags = [*revision, "--service-cutoff", "0.85", "--arm"]
        health = {"ollama_model_ready": True, "ollama_model": MODEL}
        with patch("answer_runner.runner.request_json", side_effect=[health, answered(), answered()]) as calls:
            self.invoke("answers", *flags, "rag")
            self.assertEqual(calls.call_count, 3)
            self.assertTrue(all(c.args[-1]["use_retrieval"] for c in calls.call_args_list[1:]))
        self.assertEqual(baseline.read_bytes(), prefix)
        with patch("answer_runner.runner.request_json", side_effect=[health, answered(rag=False)]) as calls:
            self.invoke("answers", *flags, "no-rag")
            self.assertEqual(calls.call_count, 2)
            self.assertFalse(calls.call_args.args[-1]["use_retrieval"])
        self.assertTrue(baseline.read_bytes().startswith(prefix))
        self.invoke("replay", *revision)
        result = json.loads((self.runs / "summary-v2.json").read_bytes())
        self.assertEqual(result["service_revisions"], {"rag": "fix", "no-rag": "rev"})
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            self.invoke("replay", "--rag-revision", "other")

    def test_amended_arm_stops_after_three_failures(self):
        from answer_runner.runner import RequestError

        self.run_original_experiment()
        health = {"ollama_model_ready": True, "ollama_model": MODEL}
        errors = [RequestError("HTTP 503")] * 3
        rows = {str(i): question(str(i)) for i in range(4)}
        sha = self.config["flags"]["manifest_sha256"]["report"]
        with (patch("answer_runner.runner.read_manifest", return_value=(rows, sha)),
              patch("answer_runner.runner.request_json", side_effect=[health, *errors]) as calls,
              redirect_stderr(io.StringIO()) as log, self.assertRaises(SystemExit)):
            self.invoke("answers", "--service-cutoff", "0.85", "--rag-revision", "fix", "--arm", "rag")
        self.assertEqual(calls.call_count, 4)
        self.assertIn("three failed requests", log.getvalue())
