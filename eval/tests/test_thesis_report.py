import csv
import json
import subprocess
import sys
import unittest
from hashlib import sha256
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory

from answer_runner.evidence import export_sheet
from retrieval_runner import DOCUMENT_TARGET, MODES, TOP_K
from test_answer_runner import TEXT, abstained, answered, question

SCRIPT = Path(__file__).resolve().parents[1] / "report" / "build.py"
NO_NETWORK = """
import runpy, sys
from pathlib import Path

def forbid_network(event, args):
    if event.startswith('socket.'):
        raise AssertionError('offline report attempted network access')

sys.addaudithook(forbid_network)
sys.argv.pop(0)
sys.path.insert(0, str(Path(sys.argv[0]).parent))
runpy.run_path(sys.argv[0], run_name='__main__')
"""


def save_json(path, data):
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def save_lines(path, rows):
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_bytes("".join(json.dumps(row) + "\n" for row in rows).encode())


def save_run(directory, config, rows):
    save_json(directory / "config.json", config)
    save_lines(directory / "results.jsonl", rows)


class ThesisReportTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.inputs = self.root / "manifests"
        self.runs = self.root / "runs"
        self.human = self.root / "human.csv"
        self.order = self.root / "order.json"
        self.blind = self.root / "blind"
        self.decisions = self.blind / "decisions.json"
        self.pair = self.runs / "report-answers-v2"
        self.save_e07()
        self.save_ratings()

    def save_e07(self):
        questions = {str(i): question(str(i), held_out=i >= 500) for i in range(100, 600)}
        manifest = self.inputs / "report.jsonl"
        save_lines(manifest, questions.values())
        digest = sha256(manifest.read_bytes()).hexdigest()
        selection = sha256(json.dumps(list(questions.values()), sort_keys=True).encode()).hexdigest()
        seeds = {"split": 94, "generation": 42, "label_sample": 99}
        answer_flags = {"top_k": 8, "timeout_seconds": 180, "temperature": 0}
        evidence = {"target": {}, "document_map_sha256": "a" * 64, "plan_sha256": "fixture",
                    "actual_pmids_sha256": "fixture", "expected_pmids_sha256": "fixture",
                    "corpus_scope": "pubmedqa"}
        protocol = {"revision": "baseline", "model": "retrieval", "split": "tune", "seeds": seeds,
                    "flags": {**evidence, "manifest_sha256": {"report": digest},
                              "answers": {**answer_flags, "model": "answers"}}}
        save_json(self.runs / "frozen.json", {"protocol": protocol, "calibration": {"cutoff": 0.85}})
        save_json(self.runs / "amendment.json", {"rag_revision": "amended", "no_rag_revision": "baseline"})
        for mode in MODES:
            for rerank in (False, True):
                config = {**protocol, "split": "report", "seeds": {"split": 94},
                          "flags": {**protocol["flags"], "manifest_sha256": digest, "selection_sha256": selection,
                                    "document_target": DOCUMENT_TARGET, "top_k": TOP_K, "retrieval": mode,
                                    "rerank": rerank}}
                name = f"report-{mode}-{'on' if rerank else 'off'}"
                save_run(self.runs / name, config, (
                    {"question_id": qid, "response": {"chunks": []}, "pmid_by_document_id": {}}
                    for qid in questions
                ))

        answered_ids = sorted(list(questions)[:50], key=lambda qid: sha256(f"99:{qid}".encode()).digest())
        rag = {qid: answered() if qid in answered_ids else abstained() for qid in questions}
        for qid in answered_ids:
            for finding in rag[qid]["key_findings"]:
                finding["text"] += f" Synthetic observation {qid}."
        rag[answered_ids[-1]]["key_findings"].pop()
        for arm, enabled, revision in (("rag", True, "amended"), ("no-rag", False, "baseline")):
            config = {"model": "answers", "revision": revision, "split": "report", "seeds": seeds,
                      "flags": {**evidence, **answer_flags, "manifest_sha256": digest,
                                "answer_score_cutoff": 0.85, "decision": True, "use_retrieval": enabled}}
            save_run(self.pair / arm, config, (
                {"question_id": qid, "response": rag[qid] if enabled else answered(rag=False)}
                for qid in questions
            ))
        export_sheet(self.human, questions, rag, seeds["label_sample"])

    def save_ratings(self):
        with self.human.open(encoding="utf-8", newline="") as stream:
            self.human_rows = list(csv.reader(stream))
        for row in self.human_rows[1:21]:
            row[-1] = "supported"
        self.write_human(self.human_rows)
        order = list(range(99))
        Random(101).shuffle(order)
        save_json(self.order, order)
        blind_rows = []
        ai = []
        for item_id, offset in enumerate(order, 1):
            row = self.human_rows[1 + offset]
            blind_rows.append({"id": item_id, "claim": row[4],
                               "passages": [e["chunk"]["text"] for e in json.loads(row[5])]})
            label = "supported" if offset < 19 else "partial" if offset in (19, 98) else "unsupported"
            ai.append({"id": item_id, "label": label, "reason": "Private synthetic rationale."})
        for n in range(9):
            save_json(self.blind / f"set{n + 1}.json", blind_rows[n * 11:(n + 1) * 11])
        save_json(self.decisions, ai[::-1])

    def write_human(self, rows):
        with self.human.open("w", encoding="utf-8", newline="") as stream:
            csv.writer(stream).writerows(rows)

    def cli(self):
        return subprocess.run([sys.executable, "-c", NO_NETWORK, str(SCRIPT), str(self.inputs), str(self.runs),
                               str(self.human), str(self.order), str(self.blind)], capture_output=True)

    def assert_rejected(self, diagnostic):
        result = self.cli()
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, b"")
        self.assertIn(diagnostic, result.stderr.decode())
        self.assertNotIn(str(self.root), result.stderr.decode())

    def test_offline_rebuild_keeps_inputs_and_excludes_blanks_from_agreement(self):
        before = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        result = self.cli()
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        self.assertEqual(result.stderr, b"")
        self.assertEqual(before, {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()})
        report = result.stdout.decode()
        for expected in ("0.100 [", "1.000 [", "0 were correct only with RAG and 450 only without RAG",
                         "| hybrid-on |", "| Precision |", "| supported | 19 | 0.1919 [0.0909, 0.3030]",
                         "| partial | 2 | 0.0202 [0.0000, 0.0515]",
                         "| unsupported | 78 | 0.7879 [0.6667, 0.8889]", "| Missing | 79 |",
                         "19/20 (95.0%); blanks are excluded"):
            self.assertIn(expected, report)
        for private in (str(self.root), TEXT, "Synthetic observation", "Private synthetic rationale", "Question 100?"):
            self.assertNotIn(private, report)

    def test_rejects_missing_duplicate_unknown_and_invalid_ai_decisions(self):
        rows = json.loads(self.decisions.read_bytes())
        for broken, error in (
            (rows[:-1], "missing IDs"),
            ([*rows[:-1], rows[0]], "duplicate ID"),
            ([{**rows[0], "id": 100}, *rows[1:]], "unexpected ID"),
            ([{**rows[0], "id": True}, *rows[1:]], "invalid row shape or ID type"),
            ([{**rows[0], "label": "unknown"}, *rows[1:]], "invalid AI label vocabulary"),
        ):
            with self.subTest(error=error):
                save_json(self.decisions, broken)
                self.assert_rejected(error)

    def test_rejects_wrong_shuffle_and_misaligned_blind_content(self):
        order = json.loads(self.order.read_bytes())
        save_json(self.order, [order[1], order[0], *order[2:]])
        self.assert_rejected("seeded zero-based permutation")
        save_json(self.order, order)
        path = self.blind / "set1.json"
        rows = json.loads(path.read_bytes())
        for change in ({"id": rows[1]["id"]}, {"claim": rows[0]["claim"] + " changed"}, {"passages": ["wrong"]}):
            with self.subTest(field=next(iter(change))):
                save_json(path, [{**rows[0], **change}, *rows[1:]])
                self.assert_rejected("duplicate ID" if "id" in change else "do not match the frozen sample")

    def test_rejects_human_id_content_and_label_changes(self):
        for col, value, error in (
            (0, "999", "does not match the frozen IDs"),
            (3, "99", "does not match the frozen IDs"),
            (5, "[]", "does not match the frozen IDs"),
            (6, "unknown", "invalid human label vocabulary"),
            (6, "supported", "expected the original 20 human ratings"),
        ):
            with self.subTest(column=col, error=error):
                rows = [row.copy() for row in self.human_rows]
                rows[21][col] = value
                self.write_human(rows)
                self.assert_rejected(error)

    def test_rejects_incomplete_answer_pairs(self):
        path = self.pair / "no-rag" / "results.jsonl"
        path.write_bytes(b"")
        self.assert_rejected("expected 500 complete report pairs")
