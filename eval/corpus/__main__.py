import argparse
import json
import os
from pathlib import Path
from time import monotonic, sleep

from . import compare_membership, freeze, load_plan, pmid_hash, write_json
from .live import (Service, isolated_target, login, mysql_documents, qdrant_documents,
                   resolve_neighbors, submit)


def secret(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise ValueError(f"set {name} for the disposable stack")
    return value


def wait_for_job(rust: Service, job_id: int, size: int, timeout: int) -> dict:
    deadline = monotonic() + timeout
    while True:
        job = rust.json("GET", f"/api/imports/{job_id}", 200)
        if job.get("id") != job_id or job.get("kind") != "pubmed":
            raise ValueError("Rust job receipt does not refer to the submitted PubMed job")
        status = job.get("status")
        if status in ("completed", "interrupted"):
            keys = ("total", "indexed", "failed", "skipped")
            counts = {key: job.get(key) for key in keys}
            if any(type(value) is not int or not 0 <= value <= size for value in counts.values()):
                raise ValueError(f"invalid progress for job {job_id}")
            if status == "completed" and (
                counts["total"] != size or counts["indexed"] + counts["failed"] != size
                or counts["skipped"] != 0
            ):
                raise ValueError(f"completed job {job_id} counts disagree with its explicit request")
            return {"status": status, **counts}
        if status != "running":
            raise ValueError(f"unexpected status for job {job_id}")
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise ValueError(f"job {job_id} still running; rerun import to resume polling")
        sleep(min(2, remaining))


def run_corpus(command, directory, plan, plan_sha, target, snapshot, connect_admin, timeout):
    report_path = directory / "verification.json"
    report_path.unlink(missing_ok=True)
    state_path = directory / "import.json"
    binding = {"target": target, "plan_sha256": plan_sha}
    if state_path.exists():
        state = json.loads(state_path.read_bytes())
        if (not isinstance(state, dict) or state.get("binding") != binding
                or not isinstance(state.get("jobs"), list)):
            raise ValueError("import journal does not match this plan and disposable stack")
    else:
        if command == "verify":
            raise ValueError("no recorded Rust import for this corpus")
        rows, points = snapshot()
        if rows or points:
            raise ValueError("initial import requires an empty disposable schema and collection")
        state = {"binding": binding, "jobs": []}
        write_json(state_path, state)

    jobs = state["jobs"]

    def inspect() -> dict:
        rows, points = snapshot()
        report = compare_membership(plan, rows, points)
        return {"format": 1, "scope": plan["scope"], **binding, **report}

    def check(report: dict) -> None:
        if not report["verified"]:
            raise ValueError(f"corpus not verified; see {report_path}")

    def complete(rust, active: dict) -> dict:
        job_id = active["job_id"]
        if job_id is None:
            raise ValueError("import receipt missing after POST; discard the disposable stack and rebuild")
        requested = active["requested_pmids"]
        outcome = wait_for_job(rust, job_id, len(requested), timeout)
        report = inspect()
        present = len(set(requested).intersection(report["actual_pmids"]))
        if outcome["status"] == "completed" and outcome["indexed"] != present:
            report["verified"] = False
            report["problems"]["job_membership_mismatch"] = [job_id]
            write_json(report_path, report)
            check(report)
        active["outcome"] = outcome
        write_json(state_path, state)
        return report

    active = jobs[-1] if jobs and "outcome" not in jobs[-1] else None
    if command == "verify":
        if active or not jobs:
            raise ValueError("finish the recorded Rust import before verifying")
        report = inspect()
    else:
        rust = None
        if active:
            if active["job_id"] is None:
                raise ValueError("import receipt missing after POST; discard the disposable stack and rebuild")
            rust = connect_admin()
            report = complete(rust, active)
        else:
            report = inspect()
        if not jobs and (report["counts"]["mysql_documents"] or report["counts"]["qdrant_points"]):
            raise ValueError("initial import requires an empty disposable schema and collection")
        if not any(report["problems"].values()) and report["missing_pmids"]:
            rust = rust or connect_admin()
            requested = report["missing_pmids"]
            job = {"job_id": None, "requested_pmids": requested,
                   "requested_pmids_sha256": pmid_hash(requested)}
            jobs.append(job)
            write_json(state_path, state)
            job["job_id"] = submit(rust, requested)
            write_json(state_path, state)
            report = complete(rust, job)

    write_json(report_path, report)
    check(report)
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description="Freeze, import and verify an isolated evaluation corpus.")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("freeze", "import", "verify"):
        command = commands.add_parser(name)
        command.add_argument("manifests", type=Path, help="E01 directory with tune.jsonl and report.jsonl")
        command.add_argument("corpus", type=Path, help="artifact directory (one writer at a time)")
        command.add_argument("--smoke", action="store_true", help="small manifests, never experiment evidence")
        command.add_argument("--python", required=True, help="disposable Python service origin")
        if name == "freeze":
            continue
        command.add_argument("--rust", required=True)
        command.add_argument("--qdrant", required=True)
        command.add_argument("--collection", required=True)
        command.add_argument("--mysql-port", type=int, required=True)
        command.add_argument("--database", required=True)
        command.add_argument("--isolated", action="store_true", required=True,
                             help="attest that Rust, Python and both stores are disposable and exclusively owned")
        if name == "import":
            command.add_argument("--wait-seconds", type=int, default=14400)
    args = parser.parse_args()

    try:
        if args.command == "freeze":
            python = Service(args.python)
            plan = freeze(args.manifests, args.corpus, args.smoke, python.origin,
                          lambda seed: resolve_neighbors(python, seed))
            print(f"Frozen {plan['counts']['final']} PMIDs: {plan['final_pmids_sha256']}")
            return

        target = isolated_target(args.rust, args.python, args.qdrant, args.collection,
                                 args.mysql_port, args.database)
        timeout = getattr(args, "wait_seconds", 0)
        if args.command == "import" and timeout <= 0:
            raise ValueError("--wait-seconds must be positive")
        plan, plan_sha = load_plan(args.manifests, args.corpus, args.smoke)
        qdrant = Service(target["qdrant"])

        def snapshot():
            return (mysql_documents(target, secret("EVAL_MYSQL_USER"), secret("EVAL_MYSQL_PASSWORD")),
                    qdrant_documents(qdrant, target["collection"]))

        def connect_admin():
            rust = Service(target["rust"])
            login(rust, secret("EVAL_ADMIN_EMAIL"), secret("EVAL_ADMIN_PASSWORD"))
            return rust

        report = run_corpus(args.command, args.corpus, plan, plan_sha, target, snapshot,
                            connect_admin, timeout)
        print(f"Verified {report['counts']['actual']} indexed PMIDs ({plan['scope']}): "
              f"{report['actual_pmids_sha256']}")
    except (OSError, ValueError) as exc:
        parser.exit(1, f"corpus: {exc}\n")


if __name__ == "__main__":
    main()
