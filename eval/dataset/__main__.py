import argparse
import json
from hashlib import sha256
from pathlib import Path

from . import LICENSE_URL, SEED, SOURCE_SHA256, SOURCE_URL, VERSION, split_pqal


def main() -> None:
    parser = argparse.ArgumentParser(description="Freeze the MedNexus PubMedQA splits.")
    parser.add_argument("source", type=Path, help="pinned upstream ori_pqal.json")
    parser.add_argument("output", type=Path, help="new directory for local manifests")
    args = parser.parse_args()

    try:
        raw = args.source.read_bytes()
        checksum = sha256(raw).hexdigest()
        if checksum != SOURCE_SHA256:
            raise ValueError(
                f"{args.source}: SHA-256 mismatch (expected {SOURCE_SHA256}, got {checksum})"
            )
        splits = split_pqal(raw)
        args.output.mkdir(parents=True)
        for name, rows in splits.items():
            with (args.output / f"{name}.jsonl").open("w", encoding="utf-8", newline="\n") as file:
                for row in rows:
                    file.write(json.dumps(row, ensure_ascii=False) + "\n")
        metadata = {
            "dataset": "PubMedQA PQA-L",
            "source_url": SOURCE_URL,
            "version": VERSION,
            "license": "MIT",
            "license_url": LICENSE_URL,
            "source_sha256": checksum,
            "seed": SEED,
            "splits": {
                name: {"questions": len(rows), "held_out": sum(row["held_out"] for row in rows)}
                for name, rows in splits.items()
            },
        }
        with (args.output / "metadata.json").open("w", encoding="utf-8", newline="\n") as file:
            file.write(json.dumps(metadata, indent=2) + "\n")
    except (OSError, ValueError) as exc:
        parser.exit(1, f"dataset: {exc}\n")

    for name, counts in metadata["splits"].items():
        print(f"{name}: {counts['questions']} questions, {counts['held_out']} held out")
    print(f"Wrote manifests and metadata to {args.output}")


if __name__ == "__main__":
    main()
