import argparse
import json
import os
from contextlib import nullcontext
from pathlib import Path
from time import monotonic
from urllib.parse import urlsplit

from answer_runner.evidence import export_sheet
from answer_runner.runner import RequestError, replay_pair, run_pair
from corpus import write_json
from retrieval_runner import MODES, read_manifest, run_sweep
from retrieval_runner.clients import mysql_lookup, search_client
from run_storage import iter_results

from . import MODEL, SEARCH, freeze, protocol


def offline(_):
    raise ValueError("incomplete retrieval sweep")


def retrieval(inputs, runs, config, live):
    flags = config["flags"]
    target = flags["target"]
    questions, sha = read_manifest(inputs / "report.jsonl")
    if sha != flags["manifest_sha256"]["report"]:
        raise ValueError("report manifest changed")
    base = {"revision": config["revision"], "model": config["model"], "split": "report",
            "seeds": {"split": config["seeds"]["split"]},
            "flags": {**flags, "manifest_sha256": sha}}
    if live:
        lookup = mysql_lookup(target["mysql_port"], target["database"],
                              os.environ["EVAL_MYSQL_USER"], os.environ["EVAL_MYSQL_PASSWORD"])
        search = search_client(target["python"])
    else:
        for mode in MODES:
            for state in ("on", "off"):
                arm = runs / f"report-{mode}-{state}"
                if not (arm / "config.json").is_file() or not (arm / "results.jsonl").is_file():
                    raise ValueError(f"missing retrieval arm: {arm}")
        lookup = nullcontext(offline)
        search = offline
    with lookup as resolve:
        snapshots = run_sweep(runs, "report", questions, base, search, resolve)
    return {arm: {key: value for key, value in metrics.items() if key not in
                  ("per_question", "document_shortfalls")} for arm, metrics in snapshots.items()}


def replay(inputs, runs, config, cutoff, sheet, rag_revision=None):
    scores = retrieval(inputs, runs, config, False)
    pair = runs / ("report-answers-v2" if rag_revision else "report-answers")
    metrics, questions, responses, saved = replay_pair(inputs, pair, rag_revision=rag_revision)
    flags = config["flags"]
    if (saved["split"] != "report" or saved["revision"] != config["revision"]
            or saved["model"] != MODEL or saved["seeds"] != config["seeds"]
            or saved["flags"]["timeout_seconds"] != flags["answers"]["timeout_seconds"]
            or saved["flags"]["answer_score_cutoff"] != cutoff
            or saved["flags"]["top_k"] != SEARCH["top_k"] or saved["flags"]["temperature"] != 0
            or any(saved["flags"].get(k) != flags[k] for k in ("target", "document_map_sha256",
                   "plan_sha256", "actual_pmids_sha256", "expected_pmids_sha256", "corpus_scope"))):
        raise ValueError("answer pair does not match freeze")
    if metrics["missing_pair_count"]:
        raise ValueError(f"missing pairs: {metrics['missing_pair_count']}; resume answers")
    if sheet:
        export_sheet(sheet, questions, responses["rag"], config["seeds"]["label_sample"])
    return {"retrieval": scores, "answers": metrics,
            "answer_seconds": {arm: sum(row["elapsed_seconds"] for row in iter_results(pair / arm))
                               for arm in responses}}


def main():
    parser = argparse.ArgumentParser(description="Frozen PubMedQA experiment; one writer per directory")
    parser.add_argument("phase", choices=("tune", "retrieval", "answers", "replay"))
    parser.add_argument("inputs", type=Path)
    parser.add_argument("corpus", type=Path)
    parser.add_argument("runs", type=Path)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--model-digest", required=True)
    parser.add_argument("--verified-exclusive", action="store_true")
    parser.add_argument("--service-cutoff", type=float)
    parser.add_argument("--sheet", type=Path)
    parser.add_argument("--rag-revision")
    parser.add_argument("--arm", choices=("rag", "no-rag"))
    args = parser.parse_args()
    if args.phase != "replay" and not args.verified_exclusive:
        parser.error("live phases require exclusive hardware and fresh E04 verification")
    if args.sheet and args.phase != "replay":
        parser.error("only replay can export a sheet")
    if args.rag_revision is not None:
        if (args.phase not in ("answers", "replay") or not args.rag_revision.strip()
                or args.rag_revision == args.revision):
            parser.error("expected a distinct RAG service revision for answers or replay")
    if bool(args.arm) != (args.phase == "answers" and bool(args.rag_revision)):
        parser.error("specify --arm only with revised live answers")
    start = monotonic()
    try:
        inputs, runs = args.inputs, args.runs
        config = protocol(inputs, args.corpus, args.revision, args.model_digest)
        flags = config["flags"]
        origin = flags["target"]["python"]
        calibration = freeze(inputs, runs, config, search_client(origin) if args.phase == "tune" else None)
        cutoff = calibration["cutoff"]
        result = calibration
        if args.phase == "retrieval":
            result = retrieval(inputs, runs, config, True)
        elif args.phase == "answers":
            if args.service_cutoff != cutoff:
                raise ValueError("restart Python with the frozen ANSWER_SCORE_CUTOFF and confirm it")
            pair = runs / ("report-answers-v2" if args.rag_revision else "report-answers")
            result = run_pair(inputs, pair, split="report", revision=args.revision,
                              rag_revision=args.rag_revision, only_arm=args.arm,
                              model=MODEL, corpus_dir=args.corpus, smoke=False,
                              corpus_id=flags["plan_sha256"], cutoff=cutoff, port=urlsplit(origin).port,
                              top_k=SEARCH["top_k"], timeout=flags["answers"]["timeout_seconds"],
                              label_seed=config["seeds"]["label_sample"])
        elif args.phase == "replay":
            result = replay(inputs, runs, config, cutoff, args.sheet, args.rag_revision)
            if args.rag_revision:
                result["service_revisions"] = {"rag": args.rag_revision, "no-rag": args.revision}
            write_json(runs / ("summary-v2.json" if args.rag_revision else "summary.json"), result)
        if args.phase != "replay":
            with (runs / "timings.jsonl").open("a", encoding="utf-8") as stream:
                phase = f"answers-v2/{args.arm}" if args.arm else args.phase
                print(json.dumps({"phase": phase, "seconds": monotonic() - start}), file=stream)
        print(json.dumps(result, indent=2))
        if args.arm:
            return 2 if result["arms"][args.arm]["missing_response_count"] else 0
        return 2 if result.get("missing_pair_count") else 0
    except (OSError, RuntimeError, RequestError, KeyError, ValueError) as exc:
        parser.exit(1, f"experiments: {exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
