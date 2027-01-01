import argparse
import json
import os
import re
from contextlib import ExitStack
from pathlib import Path

from corpus import load_plan
from corpus.live import isolated_target

from . import MODELS, read_manifest, run_sweep
from .clients import SEARCH_ATTEMPTS, SEARCH_TIMEOUT, mysql_lookup, search_client, validate_ai_url


def verified_corpus(manifests: Path, directory: Path, smoke: bool) -> tuple[dict, dict]:
    report = json.loads((directory / "verification.json").read_bytes())
    if (not isinstance(report, dict) or type(report.get("format")) is not int
            or report["format"] != 1 or report.get("verified") is not True):
        raise ValueError("E04 verification.json must record successful verification; rerun corpus verify")
    scope = "smoke" if smoke else "pubmedqa"
    if report.get("scope") != scope:
        raise ValueError(f"E04 verification scope must be {scope}; use --smoke only for a smoke corpus")

    plan, plan_sha = load_plan(manifests, directory, smoke)
    if report.get("plan_sha256") != plan_sha:
        raise ValueError("E04 verification does not match the frozen plan")
    pmid_sha = plan["final_pmids_sha256"]
    problems = report.get("problems")
    if (report.get("actual_pmids") != plan["final_pmids"]
            or report.get("expected_pmids_sha256") != pmid_sha
            or report.get("actual_pmids_sha256") != pmid_sha
            or report.get("missing_pmids") != []
            or not isinstance(problems, dict) or any(problems.values())):
        raise ValueError("E04 verified PMID membership does not match the frozen plan")
    map_sha = report.get("document_map_sha256")
    if not isinstance(map_sha, str) or not re.fullmatch(r"[a-f0-9]{64}", map_sha):
        raise ValueError("E04 verification requires a document_map_sha256 digest")

    target = report.get("target")
    if not isinstance(target, dict) or type(target.get("mysql_port")) is not int:
        raise ValueError("E04 verification requires a valid disposable target")
    try:
        target = isolated_target(**target)
    except (TypeError, ValueError) as exc:
        raise ValueError("E04 verification requires a valid disposable target") from exc

    return plan, {
        "target": target,
        "corpus_scope": scope,
        "plan_sha256": plan_sha,
        "expected_pmids_sha256": report["expected_pmids_sha256"],
        "actual_pmids_sha256": report["actual_pmids_sha256"],
        "document_map_sha256": map_sha,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Run all six MedNexus retrieval ablations.")
    parser.add_argument("manifest_dir", type=Path, help="directory from python -m dataset")
    parser.add_argument("split", choices=("tune", "report"))
    parser.add_argument("run_id", help="sweep prefix; use the same prefix to resume")
    parser.add_argument("--runs-dir", type=Path, default=Path("runs"))
    parser.add_argument("--limit", type=int, help="use the first N manifest questions for smoke")
    parser.add_argument("--revision", required=True, help="Git SHA of the evaluated checkout")
    parser.add_argument("--corpus-dir", type=Path, required=True,
                        help="E04 directory with plan.json and successful verification.json")
    parser.add_argument("--smoke", action="store_true", help="opt in to an E04 smoke corpus")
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
        plan, corpus_flags = verified_corpus(args.manifest_dir, args.corpus_dir, args.smoke)
        target = corpus_flags["target"]
        if (ai_url, args.mysql_port, args.mysql_database) != (
                target["python"], target["mysql_port"], target["database"]):
            raise ValueError("CLI Python or MySQL target does not match E04 verification")
        questions, manifest_sha256 = read_manifest(args.manifest_dir / f"{args.split}.jsonl")
        if manifest_sha256 != plan["manifest_sha256"][args.split]:
            raise ValueError("selected manifest does not match the frozen E04 plan")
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
                **corpus_flags,
                "manifest_sha256": manifest_sha256,
                "search_timeout_seconds": SEARCH_TIMEOUT,
                "search_attempts": SEARCH_ATTEMPTS,
            },
        }
        with ExitStack() as stack:
            lookup = None

            def resolve_pmids(ids):
                nonlocal lookup
                if lookup is None:
                    lookup = stack.enter_context(mysql_lookup(
                        args.mysql_port, args.mysql_database, user, password,
                    ))
                return lookup(ids)

            metrics = run_sweep(args.runs_dir, args.run_id, questions, config,
                                search_client(ai_url), resolve_pmids)
    except (ValueError, OSError, RuntimeError) as exc:
        parser.exit(1, f"retrieval_runner: {exc}\n")

    for arm, snapshot in metrics.items():
        print(f"{arm}: scored {snapshot['scored_count']}, held out {snapshot['held_out_count']}, "
              f"shortfalls {len(snapshot['document_shortfalls'])}")


if __name__ == "__main__":
    main()
