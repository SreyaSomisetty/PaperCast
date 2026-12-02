"""Structured log events and per-process counters (spec: Logging, Counters).

Passage text is never logged. Query text appears only at DEBUG, truncated; at
INFO a query is identified by a short hash.
"""
from __future__ import annotations

import hashlib
import json
import logging
from collections import Counter, deque
from datetime import datetime, timezone

_log = logging.getLogger("papercast.retrieval")

counters: Counter[str] = Counter()


def emit(level: int, event: str, **fields: object) -> None:
    """Write one JSON log line for `event`."""
    if not _log.isEnabledFor(level):
        return
    line = {
        "ts": utc_now(),
        "level": logging.getLevelName(level),
        "event": event,
        **fields,
    }
    _log.log(level, json.dumps(line, default=str))


_recent_latency_ms: deque[int] = deque(maxlen=1000)
_recent_top_scores: deque[float] = deque(maxlen=1000)


def record_query(top_score: float, latency_ms: int, min_score: float) -> None:
    """Track the spec's query counters (Table 18) for the latest 1000 queries."""
    counters["queries_total"] += 1
    if top_score == 0.0:
        counters["queries_empty"] += 1
    if top_score < min_score:
        counters["queries_below_min_score"] += 1
    _recent_latency_ms.append(latency_ms)
    _recent_top_scores.append(top_score)


def _percentile(values: list[float], fraction: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(fraction * len(ordered)))]


def query_stats() -> dict[str, float | int]:
    """Counters plus latency and top-score distributions, for the CLI."""
    stats: dict[str, float | int] = dict(counters)
    if _recent_latency_ms:
        latencies = list(_recent_latency_ms)
        scores = list(_recent_top_scores)
        stats["retrieve_latency_ms_p50"] = _percentile(latencies, 0.5)
        stats["retrieve_latency_ms_p95"] = _percentile(latencies, 0.95)
        stats["top_score_mean"] = round(sum(scores) / len(scores), 4)
        stats["top_score_p10"] = _percentile(scores, 0.1)
    return stats


def reset() -> None:
    counters.clear()
    _recent_latency_ms.clear()
    _recent_top_scores.clear()


def query_hash(query: str) -> str:
    return hashlib.sha256(query.encode()).hexdigest()[:8]


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
