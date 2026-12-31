import argparse
import json
import os
import re
from pathlib import Path

from . import MODELS, read_manifest, run_sweep
from .clients import SEARCH_ATTEMPTS, SEARCH_TIMEOUT, mysql_lookup, search_client, validate_ai_url


def main() -> None:
    parser = argparse.ArgumentParser(description="Run all six MedNexus retrieval ablations.")
    parser.add_argument("manifest_dir", type=Path, help="directory from python -m dataset")
    parser.add_argument("split", choices=("tune", "report"))
    parser.add_argument("run_id", help="sweep prefix; use the same prefix to resume")
    parser.add_argument("--runs-dir", type=Path, default=Path("runs"))
    parser.add_argument("--limit", type=int, help="use the first N manifest questions for smoke")
    parser.add_argument("--revision", required=True, help="Git SHA of the evaluated checkout")
    parser.add_argument("--corpus-sha256", required=True, help="SHA-256 of the frozen corpus list")
    parser.add_argument("--ai-url", required=True, help="disposable AI service loopback origin")
    parser.add_argument("--mysql-port", type=int, required=True)
    parser.add_argument("--mysql-database", required=True)
    parser.add_argument("--disposable", action="store_true", required=True,
                        help="confirm the AI service and MySQL target isolated evaluation stores")
    args = parser.parse_args()

    try:
        ai_url = validate_ai_url(args.ai_url)
        if not 1 <= args.mysql_port <= 65535 or not args.mysql_database.strip():
            raise ValueError("provide an explicit evaluation MySQL port and database")
        if not re.fullmatch(r"[a-f0-9]{64}", args.corpus_sha256):
            raise ValueError("--corpus-sha256 must be a lowercase SHA-256 hex digest")
        questions, manifest_sha256 = read_manifest(args.manifest_dir / f"{args.split}.jsonl")
        metadata = json.loads((args.manifest_dir / "metadata.json").read_bytes())
        if not isinstance(metadata, dict) or type(metadata.get("seed")) is not int:
            raise ValueError("E01 metadata.json must contain the integer split seed")
        if args.limit is not None:
            if not 1 <= args.limit <= len(questions):
                raise ValueError("--limit must be between 1 and the number of manifest questions")
            questions = questions[:args.limit]
        user = os.environ.get("EVAL_MYSQL_USER")
        password = os.environ.get("EVAL_MYSQL_PASSWORD")
        if not user or not password:
            raise ValueError("set EVAL_MYSQL_USER and EVAL_MYSQL_PASSWORD for the read-only account")
        config = {
            "revision": args.revision,
            "model": MODELS,
            "split": args.split,
            "seeds": {"split": metadata["seed"]},
            "flags": {
                "ai_url": ai_url,
                "mysql_port": args.mysql_port,
                "mysql_database": args.mysql_database,
                "corpus_sha256": args.corpus_sha256,
                "manifest_sha256": manifest_sha256,
                "search_timeout_seconds": SEARCH_TIMEOUT,
                "search_attempts": SEARCH_ATTEMPTS,
            },
        }
        with mysql_lookup(args.mysql_port, args.mysql_database, user, password) as resolve_pmids:
            metrics = run_sweep(args.runs_dir, args.run_id, questions, config,
                                search_client(ai_url), resolve_pmids)
    except (ValueError, OSError, RuntimeError) as exc:
        parser.exit(1, f"retrieval_runner: {exc}\n")

    for arm, snapshot in metrics.items():
        print(f"{arm}: scored {snapshot['scored_count']}, held out {snapshot['held_out_count']}, "
              f"shortfalls {len(snapshot['document_shortfalls'])}")


if __name__ == "__main__":
    main()
