import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from dataset import split_pqal


def labeled_records():
    return {
        str(pmid): {
            "QUESTION": f"Does measure {pmid} change by 1 °C?",
            "final_decision": ("yes", "no", "maybe")[pmid % 3],
            "CONTEXTS": ["Not included in the manifest."],
        }
        for pmid in range(1, 1001)
    }


def encode(records):
    return json.dumps(records, ensure_ascii=False).encode("utf-8")


class DatasetTests(unittest.TestCase):
    def test_covers_source_with_disjoint_splits_and_exact_holdout_counts(self):
        records = labeled_records()
        splits = split_pqal(encode(records))
        self.assertEqual(set(splits), {"tune", "report"})
        gold_sets = {}
        excluded_golds = set()
        included_golds = set()
        for name, rows in splits.items():
            with self.subTest(split=name):
                self.assertEqual(len(rows), 500)
                self.assertEqual(sum(row["held_out"] for row in rows), 100)
                gold_sets[name] = {row["gold_pmid"] for row in rows}
                self.assertEqual(len(gold_sets[name]), 500)
                for row in rows:
                    pmid = row["gold_pmid"]
                    self.assertIs(type(row["held_out"]), bool)
                    self.assertEqual(row, {
                        "question_id": pmid,
                        "question": records[pmid]["QUESTION"],
                        "gold_pmid": pmid,
                        "decision": records[pmid]["final_decision"],
                        "held_out": row["held_out"],
                    })
                    if row["held_out"]:
                        excluded_golds.add(pmid)
                    else:
                        included_golds.add(pmid)
        self.assertTrue(gold_sets["tune"].isdisjoint(gold_sets["report"]))
        self.assertEqual(gold_sets["tune"] | gold_sets["report"], set(records))
        self.assertEqual(len(excluded_golds), 200)
        self.assertTrue(excluded_golds.isdisjoint(included_golds))

    def test_reproducible_regardless_of_source_key_order(self):
        records = labeled_records()
        raw = encode(records)
        reordered = encode(dict(reversed(records.items())))
        splits = split_pqal(raw, seed=94)
        self.assertEqual(split_pqal(reordered, seed=94), splits)
        self.assertNotEqual(split_pqal(raw, seed=95)["tune"], splits["tune"])

    def test_rejects_wrong_top_level_or_record_count(self):
        with self.assertRaisesRegex(ValueError, "object keyed by PMID"):
            split_pqal(b"[]")
        records = labeled_records()
        records.pop("1000")
        with self.assertRaisesRegex(ValueError, "expected 1000 labeled records, got 999"):
            split_pqal(encode(records))

    def test_rejects_duplicate_and_aliased_gold_ids(self):
        records = labeled_records()
        raw = encode(records)
        duplicate = b'{"1": ' + encode(records["1"]) + b", " + raw[1:]
        with self.assertRaisesRegex(ValueError, "duplicate JSON key: '1'"):
            split_pqal(duplicate)
        records["01"] = records.pop("1000")
        with self.assertRaisesRegex(ValueError, "invalid PMID key: '01'"):
            split_pqal(encode(records))

    def test_rejects_malformed_records(self):
        cases = (
            (None, "expected a record object"),
            ({"final_decision": "yes"}, "QUESTION"),
            ({"QUESTION": "  ", "final_decision": "yes"}, "QUESTION"),
            ({"QUESTION": "Example?", "final_decision": "unknown"}, "final_decision"),
        )
        records = labeled_records()
        for row, message in cases:
            with self.subTest(row=row):
                records["1"] = row
                with self.assertRaisesRegex(ValueError, f"PMID 1: {message}"):
                    split_pqal(encode(records))
        with self.assertRaises(json.JSONDecodeError):
            split_pqal(b'{"1":')

    def test_cli_rejects_unpinned_source_without_creating_output(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "ori_pqal.json"
            output = Path(directory) / "manifests"
            source.write_bytes(encode(labeled_records()))
            result = subprocess.run(
                [sys.executable, "-m", "dataset", str(source), str(output)],
                cwd=Path(__file__).resolve().parents[1],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 1)
            self.assertIn("SHA-256 mismatch", result.stderr)
            self.assertFalse(output.exists())
