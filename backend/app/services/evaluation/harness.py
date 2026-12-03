"""Run both workflows over one document and produce a comparison report.

Ingests a PDF (or reuses an already-ingested document), builds its retrieval
index, then runs the baseline and PaperCast arms and returns both records plus a
small comparison. JSON output mirrors the retrieval evaluation's format so the
two reports look alike.
"""
from __future__ import annotations

import json
from pathlib import Path

from app.core.schemas import Document, ExplanationMode, ListenerProfile
from app.services import document_understanding, retrieval
from app.services.evaluation.metrics import RunRecord
from app.services.evaluation.runners import run_baseline, run_papercast


def ingest(pdf_path: Path) -> Document:
    """Extract and index a PDF exactly as the app's upload path does."""
    document_id = pdf_path.stem
    document = document_understanding.extract(document_id, pdf_path)
    retrieval.build_index(document)
    return document


def compare(
    document: Document,
    profile: ListenerProfile = ListenerProfile.STUDENT,
    mode: ExplanationMode = ExplanationMode.QUICK_BRIEF,
) -> dict:
    """Run both arms over `document` and return records plus a comparison."""
    baseline = run_baseline(document, profile, mode)
    papercast = run_papercast(document, profile, mode)
    return {
        "document_id": document.document_id,
        "profile": profile.value,
        "mode": mode.value,
        "runs": [baseline.model_dump(), papercast.model_dump()],
        "comparison": _comparison(baseline, papercast),
    }


def _comparison(baseline: RunRecord, papercast: RunRecord) -> dict:
    """The headline deltas between the two arms."""
    return {
        "faithfulness_baseline": baseline.metrics.faithfulness,
        "faithfulness_papercast": papercast.metrics.faithfulness,
        "unsupported_baseline": baseline.metrics.unsupported,
        "unsupported_papercast": papercast.metrics.unsupported,
        "latency_ms_baseline": baseline.latency_ms,
        "latency_ms_papercast": papercast.latency_ms,
        "retries_papercast": papercast.retries,
    }


def write_json(path: Path, report: dict) -> None:
    path.write_text(json.dumps(report, indent=2), encoding="utf-8")
