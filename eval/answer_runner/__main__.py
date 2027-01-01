import argparse
import json
import sys
from pathlib import Path

from .evidence import export_sheet
from .runner import RequestError, pair_path, replay_pair, run_pair


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run or replay paired PubMedQA answer comparisons.")
    commands = parser.add_subparsers(dest="command", required=True)
    live = commands.add_parser("run", help="call the local AI service, resuming completed rows")
    replay = commands.add_parser("replay", help="recompute scores and optionally export labels offline")
    for subparser in (live, replay):
        subparser.add_argument("manifest_dir", type=Path, help="directory containing E01 manifests")
        subparser.add_argument("run_id")
        subparser.add_argument("--runs-dir", type=Path, default=Path("runs"))
    live.add_argument("--split", choices=("tune", "report"), default="report")
    live.add_argument("--revision", required=True, help="Git commit for the evaluated service")
    live.add_argument("--model", required=True, help="expected exact Ollama tag")
    live.add_argument("--corpus-id", required=True, help="operator label for the verified corpus")
    live.add_argument("--corpus-dir", type=Path, required=True,
                      help="E04 directory with plan.json and successful verification.json")
    live.add_argument("--smoke", action="store_true", help="require E04 smoke instead of full scope")
    live.add_argument("--cutoff", required=True, type=float, help="configured ANSWER_SCORE_CUTOFF")
    live.add_argument("--port", type=int, default=8000, help="AI service port on 127.0.0.1")
    live.add_argument("--top-k", type=int, default=8)
    live.add_argument("--timeout", type=float, default=180.0)
    live.add_argument("--label-seed", type=int, default=99)
    replay.add_argument("--label-sheet", type=Path, help="new output CSV, for a complete report pair")
    args = parser.parse_args(argv)

    try:
        directory = pair_path(args.runs_dir, args.run_id)
        if args.command == "run":
            metrics = run_pair(
                args.manifest_dir, directory, split=args.split, revision=args.revision,
                model=args.model, corpus_id=args.corpus_id, cutoff=args.cutoff,
                port=args.port, top_k=args.top_k, timeout=args.timeout,
                label_seed=args.label_seed, corpus_dir=args.corpus_dir, smoke=args.smoke,
            )
        else:
            metrics, questions, responses, config = replay_pair(args.manifest_dir, directory)
            if args.label_sheet is not None:
                if config["split"] != "report" or metrics["missing_pair_count"]:
                    raise ValueError("label sheet requires a complete report pair")
                seeds = config.get("seeds")
                seed = seeds.get("label_sample") if isinstance(seeds, dict) else None
                if type(seed) is not int:
                    raise ValueError("invalid recorded label_sample seed")
                size = export_sheet(args.label_sheet, questions, responses["rag"], seed)
                print(
                    f"Exported findings from {size} sampled answers to {args.label_sheet}",
                    file=sys.stderr,
                )
        print(json.dumps(metrics, indent=2))
        return 2 if metrics["missing_pair_count"] else 0
    except (RequestError, OSError, ValueError) as exc:
        parser.exit(1, f"answer_runner: {exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
