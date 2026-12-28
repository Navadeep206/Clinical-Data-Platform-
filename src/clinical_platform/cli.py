"""Command-line interface for the clinical data pipeline."""

from __future__ import annotations

import argparse
import csv
import json
import sqlite3
import sys
from pathlib import Path

import duckdb

from clinical_platform.application import count_aggregate, locate_audit_record, run_pipeline
from clinical_platform.privacy_ledger import PrivacyBudgetExhausted


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="clinical-platform")
    commands = parser.add_subparsers(dest="command", required=True)

    run = commands.add_parser("run", help="ingest, normalize, de-identify, and answer the research question")
    run.add_argument("--data-dir", type=Path, required=True, help="folder containing the four source CSV files")
    run.add_argument("--output-dir", type=Path, default=Path("build"))

    count = commands.add_parser("count", help="release a differentially private aggregate count")
    count.add_argument("--database", type=Path, default=Path("build/clinical.duckdb"))
    count.add_argument("--kind", choices=("diagnosis", "lab", "drug"), required=True)
    count.add_argument("--value", required=True, help="SNOMED/LOINC code or normalized drug name")
    count.add_argument("--greater-than", type=float, help="optional numeric threshold for a lab query")

    audit = commands.add_parser("audit", help="resolve an opaque audit reference locally")
    audit_commands = audit.add_subparsers(dest="audit_command", required=True)
    locate = audit_commands.add_parser("locate", help="find its source CSV row using the original data")
    locate.add_argument("--data-dir", type=Path, required=True)
    locate.add_argument("--output-dir", type=Path, default=Path("build"))
    locate.add_argument("--record-ref", required=True)
    return parser


def main() -> int:
    args = _parser().parse_args()
    if args.command == "run":
        try:
            summary = run_pipeline(args.data_dir, args.output_dir)
        except (OSError, ValueError, RuntimeError, duckdb.Error) as error:
            print(f"error: {error}", file=sys.stderr)
            return 1
        answer = summary["research_answer"]
        shown = "SUPPRESSED (<10)" if answer is None else str(answer)
        print(f"Research answer: {shown}")
        print(f"Outputs: {args.output_dir.resolve()}")
        return 0

    if args.command == "audit":
        try:
            source_file, source_row = locate_audit_record(
                args.output_dir, args.data_dir, args.record_ref
            )
        except (OSError, ValueError, csv.Error) as error:
            print(f"error: {error}", file=sys.stderr)
            return 1
        print(json.dumps({"source_file": source_file, "source_row": source_row}))
        return 0

    try:
        result = count_aggregate(args.database, args.kind, args.value, args.greater_than)
    except PrivacyBudgetExhausted as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    except (OSError, ValueError, sqlite3.Error, duckdb.Error) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    if result is None:
        print("SUPPRESSED (noisy count below 10)")
        return 2
    print(json.dumps({"count": result}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
