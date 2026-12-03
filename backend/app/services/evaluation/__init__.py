"""End-to-end evaluation: baseline vs. PaperCast.

Runs the same document through a naive baseline (summarize-then-read, no
retrieval or verification) and the full PaperCast pipeline, then records
comparable per-run metrics (latency, retries, faithfulness, claim counts). This
is the cross-cutting evaluation the Phase 1 completion criteria call for: "one
baseline run and one PaperCast run are recorded."

Distinct from ``app/services/retrieval/evaluation.py``, which measures retrieval
quality on a gold set. This package measures the whole upload-to-script path.
"""
from app.services.evaluation.metrics import RunRecord, claim_metrics

__all__ = ["RunRecord", "claim_metrics"]
