"""The per-run record and the claim metrics derived from a verification report.

Faithfulness is the share of substantive claims the verifier marks SUPPORTED.
It must be computed from the *pre-remediation* report (before retry and
hedge/drop), otherwise an approved PaperCast run always shows zero unsupported
claims and the baseline comparison is meaningless. The runners capture that
report explicitly; these functions only aggregate what they are given.
"""
from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, Field

from app.core.schemas import ClaimStatus, VerificationReport


class ClaimMetrics(BaseModel):
    """Counts and faithfulness derived from a verification report."""

    total: int = 0
    supported: int = 0
    partial: int = 0
    unsupported: int = 0
    hedged: int = 0
    dropped: int = 0
    faithfulness: float = 0.0  # supported / total, 0.0 when there are no claims


class RunRecord(BaseModel):
    """One evaluation run of one workflow over one document (EV-2)."""

    run_id: str
    document_id: str
    workflow: str  # "baseline" | "papercast"
    config: dict = Field(default_factory=dict)
    latency_ms: int = 0
    retries: int = 0
    segments: int = 0
    approved: bool = False
    metrics: ClaimMetrics = Field(default_factory=ClaimMetrics)
    # Cost is not applicable in Phase 1 (generation/verification are stubs and
    # TTS is the offline mock). Recorded as None; wired when hosted models land.
    cost_usd: Optional[float] = None


def claim_metrics(report: Optional[VerificationReport]) -> ClaimMetrics:
    """Aggregate claim statuses from a verification report into counts + rate.

    Pass the pre-remediation report to measure a workflow's raw faithfulness.
    A missing report (e.g. a baseline with no verification) yields empty metrics.
    """
    if report is None or not report.checks:
        return ClaimMetrics()

    counts = {status: 0 for status in ClaimStatus}
    for check in report.checks:
        counts[check.status] += 1

    total = len(report.checks)
    supported = counts[ClaimStatus.SUPPORTED]
    return ClaimMetrics(
        total=total,
        supported=supported,
        partial=counts[ClaimStatus.PARTIAL],
        unsupported=counts[ClaimStatus.UNSUPPORTED],
        hedged=counts[ClaimStatus.HEDGED],
        dropped=counts[ClaimStatus.DROPPED],
        faithfulness=round(supported / total, 4) if total else 0.0,
    )
