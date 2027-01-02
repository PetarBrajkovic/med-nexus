import argparse
import csv
import sys
from pathlib import Path

if __name__ == "__main__":
    eval_dir = Path(__file__).resolve().parents[1]
    sys.path[:0] = [str(eval_dir), str(eval_dir / "statistics")]

from answer_runner.runner import replay_pair
from citations import DRAWS, SEED, ReportInputError, aligned_ai_labels, citation_scores, frozen_sample, load_json
from report import report as statistics_report
from tables import markdown


def build(inputs, runs, human, order, blind):
    amendment = load_json(runs / "amendment.json", "E07 answer amendment")
    if not isinstance(amendment, dict) or not amendment.get("rag_revision"):
        raise ReportInputError("missing E07 RAG revision in the answer amendment")
    summary, questions, responses, config = replay_pair(
        inputs, runs / "report-answers-v2", rag_revision=amendment["rag_revision"],
    )
    if (summary["paired_count"] != 500 or len(questions) != 500
            or sum(q["held_out"] for q in questions.values()) != 100):
        raise ReportInputError("expected 500 complete report pairs, including 100 held-out questions")
    sample, human_labels = frozen_sample(questions, responses["rag"], config["seeds"]["label_sample"], human)
    ai_labels = aligned_ai_labels(sample, order, blind)
    stats = statistics_report(inputs, runs, labels=None, seed=SEED, draws=DRAWS)
    if any(metric["denominator"] != 400 for scores in stats["retrieval"].values()
           for metric in scores.values()):
        raise ReportInputError("expected all 400 retained report questions in every retrieval arm")
    return markdown(stats, citation_scores(sample, human_labels, ai_labels))


def main():
    parser = argparse.ArgumentParser(description="Rebuild E09 aggregate Markdown offline from private E07 inputs")
    parser.add_argument("inputs", type=Path, help="frozen PQA-L manifest directory")
    parser.add_argument("runs", type=Path, help="frozen E07 run directory with the v2 answer amendment")
    parser.add_argument("human", type=Path, help="original partially rated human CSV")
    parser.add_argument("order", type=Path, help="saved zero-based shuffle order JSON")
    parser.add_argument("blind", type=Path, help="directory with nine blinded sets and saved decisions.json")
    try:
        report = build(**vars(parser.parse_args()))
    except ReportInputError as exc:
        parser.exit(1, f"E09: {exc}\n")
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, csv.Error):
        parser.exit(1, "E09: invalid or unreadable frozen run or manifest; check the private E07 archive\n")
    sys.stdout.buffer.write(report.encode("utf-8"))


if __name__ == "__main__":
    main()
