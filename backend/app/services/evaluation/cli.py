"""Baseline vs. PaperCast evaluation from the command line.

Run from `backend/`:

    python -m app.services.evaluation.cli run path/to/paper.pdf
    python -m app.services.evaluation.cli run paper.pdf --mode deep_dive --json out.json

Ingests the PDF, builds its index, runs both workflows over the same document,
prints a comparison table, and optionally writes a JSON report. This produces
the "one baseline run and one PaperCast run are recorded" artifact the Phase 1
completion criteria call for.
"""
from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from app.core.schemas import ExplanationMode, ListenerProfile
from app.services.evaluation import harness


def _out(text: str = "") -> None:
    sys.stdout.write(text + "\n")


def cmd_run(args: argparse.Namespace) -> int:
    pdf = Path(args.pdf)
    if not pdf.exists():
        _out(f"No such file: {pdf}")
        return 1

    _out(f"Ingesting {pdf.name} ...")
    document = harness.ingest(pdf)
    if not document.chunks:
        _out("No extractable text in this PDF; nothing to evaluate.")
        return 1

    report = harness.compare(
        document,
        profile=ListenerProfile(args.profile),
        mode=ExplanationMode(args.mode),
    )

    _print_report(report)

    if args.json:
        harness.write_json(Path(args.json), report)
        _out(f"\nWrote {args.json}")
    return 0


def _print_report(report: dict) -> None:
    _out()
    _out(f"Document: {report['document_id']}  "
         f"(profile={report['profile']}, mode={report['mode']})")
    _out()
    header = f"{'metric':<26}{'baseline':>12}{'papercast':>12}"
    _out(header)
    _out("-" * len(header))
    runs = {r["workflow"]: r for r in report["runs"]}
    b, p = runs["baseline"], runs["papercast"]
    rows = [
        ("segments", b["segments"], p["segments"]),
        ("claims checked", b["metrics"]["total"], p["metrics"]["total"]),
        ("supported", b["metrics"]["supported"], p["metrics"]["supported"]),
        ("unsupported", b["metrics"]["unsupported"], p["metrics"]["unsupported"]),
        ("faithfulness", b["metrics"]["faithfulness"], p["metrics"]["faithfulness"]),
        ("retries", b["retries"], p["retries"]),
        ("latency (ms)", b["latency_ms"], p["latency_ms"]),
        ("approved", b["approved"], p["approved"]),
    ]
    for label, bv, pv in rows:
        _out(f"{label:<26}{str(bv):>12}{str(pv):>12}")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.services.evaluation.cli",
        description="Baseline vs. PaperCast end-to-end evaluation.",
    )
    parser.add_argument("--verbose", action="store_true", help="show log events")
    commands = parser.add_subparsers(dest="command", required=True)

    run = commands.add_parser("run", help="run both workflows over one PDF")
    run.add_argument("pdf", help="path to a PDF to evaluate")
    run.add_argument(
        "--profile", choices=[p.value for p in ListenerProfile], default="student"
    )
    run.add_argument(
        "--mode", choices=[m.value for m in ExplanationMode], default="quick_brief"
    )
    run.add_argument("--json", type=Path, help="also write the report as JSON")
    run.set_defaults(run=cmd_run)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    logging.getLogger("papercast").setLevel(
        logging.DEBUG if args.verbose else logging.ERROR
    )
    return args.run(args)


if __name__ == "__main__":
    sys.exit(main())
