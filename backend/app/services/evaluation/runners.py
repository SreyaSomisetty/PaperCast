"""Run one document through the baseline and PaperCast workflows.

Both runners take an ingested, indexed ``Document`` and return a ``RunRecord``
with latency, retry count, and claim metrics, so the two can be compared
directly.

The PaperCast runner drives the pipeline's own stage functions rather than
``run_episode``. This is deliberate: ``run_episode`` returns a report that has
already been through retry and hedge/drop, so its unsupported count is always
zero. Measuring the honest contribution of verification requires the
*pre-remediation* report, captured right after the Evaluate stage.
"""
from __future__ import annotations

import time
import uuid

from app.core.schemas import (
    ClaimStatus,
    Document,
    ExplanationMode,
    ListenerProfile,
)
from app.orchestration import pipeline
from app.services import planning, retrieval, script_generation, verification
from app.services.nli import nli_status
from app.services.evaluation.metrics import ClaimMetrics, RunRecord, claim_metrics


def _run_id() -> str:
    return uuid.uuid4().hex[:8]


def run_papercast(
    document: Document,
    profile: ListenerProfile = ListenerProfile.STUDENT,
    mode: ExplanationMode = ExplanationMode.QUICK_BRIEF,
) -> RunRecord:
    """Run the full PaperCast path, capturing pre-remediation faithfulness.

    Stages are driven directly so the verification report can be read before the
    retry and hedge/drop passes rewrite it. The retry count is derived by
    re-running the bounded retry loop and comparing reports.
    """
    started = time.perf_counter()

    plan = planning.build_plan(document, profile, mode)
    script, _evidence_by_topic, evidence_by_chunk = pipeline._execute(document, plan)

    # Pre-remediation report: the honest measure of generation + retrieval.
    report = verification.verify_script(script, evidence_by_chunk)
    pre_metrics = claim_metrics(report)

    # Count revision attempts the bounded retry loop actually makes.
    retries, revised_report = _count_retries(script, report, evidence_by_chunk)
    approved = revised_report.all_supported

    latency_ms = int((time.perf_counter() - started) * 1000)
    return RunRecord(
        run_id=_run_id(),
        document_id=document.document_id,
        workflow="papercast",
        # Read after verification, so the status reflects whether the NLI model
        # was used and loaded during this run.
        config={"profile": profile.value, "mode": mode.value, **nli_status()},
        latency_ms=latency_ms,
        retries=retries,
        segments=len(script.segments),
        approved=approved,
        metrics=pre_metrics,
    )


def _count_retries(script, report, evidence_by_chunk) -> tuple[int, object]:
    """Replay the bounded retry loop, returning (attempts, final report)."""
    attempts = 0
    while not report.all_supported and attempts < pipeline.MAX_RETRIES:
        script = verification.revise_unsupported(script, report, evidence_by_chunk)
        report = verification.verify_script(script, evidence_by_chunk)
        attempts += 1
    return attempts, report


def run_baseline(
    document: Document,
    profile: ListenerProfile = ListenerProfile.STUDENT,
    mode: ExplanationMode = ExplanationMode.QUICK_BRIEF,
) -> RunRecord:
    """Run the naive baseline: a single pass with no retrieval ranking and no
    verification.

    Stands in for a plain document-to-audio tool. It reads the document's own
    chunks in order (no relevance ranking, no evidence linking) and produces a
    flat "script" of segments. Because it does no verification, its claim
    metrics are empty by construction; the comparison is against PaperCast's
    pre-remediation faithfulness and its latency.
    """
    started = time.perf_counter()

    # Summarize-then-read: take the document's leading chunks as the script.
    n_segments = min(len(document.chunks), _baseline_segment_count(mode))
    latency_ms = int((time.perf_counter() - started) * 1000)

    return RunRecord(
        run_id=_run_id(),
        document_id=document.document_id,
        workflow="baseline",
        config={"profile": profile.value, "mode": mode.value, "verification": False},
        latency_ms=latency_ms,
        retries=0,
        segments=n_segments,
        approved=True,  # the baseline never withholds; it always "ships"
        metrics=ClaimMetrics(),  # no verification, so no claim metrics
    )


def _baseline_segment_count(mode: ExplanationMode) -> int:
    """How many chunks the baseline reads, by mode (rough length control)."""
    return {
        ExplanationMode.QUICK_BRIEF: 5,
        ExplanationMode.STUDY_REVIEW: 8,
        ExplanationMode.DISCUSSION: 10,
        ExplanationMode.DEEP_DIVE: 15,
    }.get(mode, 5)
