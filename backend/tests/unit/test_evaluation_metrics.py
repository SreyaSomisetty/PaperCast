"""Tests for evaluation claim metrics and the run record."""
from __future__ import annotations

from app.core.schemas import ClaimCheck, ClaimStatus, VerificationReport
from app.services.evaluation import RunRecord, claim_metrics


def _report(*statuses: ClaimStatus) -> VerificationReport:
    return VerificationReport(
        document_id="d1",
        checks=[
            ClaimCheck(segment_id=f"s{i}", claim=f"claim {i}", status=st)
            for i, st in enumerate(statuses)
        ],
    )


def test_metrics_counts_and_faithfulness() -> None:
    report = _report(
        ClaimStatus.SUPPORTED,
        ClaimStatus.SUPPORTED,
        ClaimStatus.UNSUPPORTED,
        ClaimStatus.PARTIAL,
    )
    m = claim_metrics(report)
    assert m.total == 4
    assert m.supported == 2
    assert m.unsupported == 1
    assert m.partial == 1
    assert m.faithfulness == 0.5  # 2 of 4


def test_metrics_empty_report() -> None:
    m = claim_metrics(None)
    assert m.total == 0
    assert m.faithfulness == 0.0

    m2 = claim_metrics(VerificationReport(document_id="d1", checks=[]))
    assert m2.total == 0
    assert m2.faithfulness == 0.0


def test_metrics_all_supported() -> None:
    m = claim_metrics(_report(ClaimStatus.SUPPORTED, ClaimStatus.SUPPORTED))
    assert m.faithfulness == 1.0
    assert m.supported == 2


def test_metrics_counts_every_status() -> None:
    m = claim_metrics(
        _report(
            ClaimStatus.SUPPORTED,
            ClaimStatus.UNSUPPORTED,
            ClaimStatus.PARTIAL,
            ClaimStatus.HEDGED,
            ClaimStatus.DROPPED,
        )
    )
    assert (m.supported, m.unsupported, m.partial, m.hedged, m.dropped) == (1, 1, 1, 1, 1)
    assert m.total == 5
    assert m.faithfulness == 0.2


def test_run_record_defaults() -> None:
    r = RunRecord(run_id="r1", document_id="d1", workflow="baseline")
    assert r.retries == 0
    assert r.approved is False
    assert r.cost_usd is None
    assert r.metrics.total == 0
