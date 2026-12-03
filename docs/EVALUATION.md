# Evaluation: Baseline vs. PaperCast

Owner: Manasa Sadhu · Phase 1

The evaluation harness runs the same document through two workflows and records
comparable per-run metrics, producing the artifact the Phase 1 completion
criteria call for: *"one baseline run and one PaperCast run are recorded."*

This is the **end-to-end** evaluation (upload → script). It is separate from
`app/services/retrieval/evaluation.py`, which measures retrieval quality on a
gold set.

## The two workflows

| Workflow | What it does | Verification |
|----------|--------------|--------------|
| **baseline** | Summarize-then-read: reads the document's leading chunks in order, no relevance ranking, no evidence linking. Stands in for a plain document-to-audio tool. | None |
| **papercast** | The full pipeline: plan → retrieve → generate (evidence-linked) → verify. | Yes |

## Metrics recorded per run

From `app/services/evaluation/metrics.py` (`RunRecord`, `ClaimMetrics`):

- **faithfulness** — share of substantive claims marked `SUPPORTED`
- **supported / unsupported / partial / hedged / dropped** — claim counts
- **retries** — revision attempts the bounded retry loop made (≤ `MAX_RETRIES`)
- **latency_ms** — wall-clock for the run
- **segments** — number of script segments
- **approved** — whether the script passed
- **cost_usd** — `null` in Phase 1 (see caveat below)

### Why faithfulness is measured before remediation

`run_episode` returns a report that has already been through retry and
hedge/drop, so an approved episode always shows zero unsupported claims. To
measure the honest contribution of verification, the PaperCast runner drives the
pipeline's stage functions directly and reads the verification report **right
after the Evaluate stage**, before retry/hedge rewrite it
(`runners.run_papercast`).

## Run it

From `backend/` with the virtualenv active:

```bash
# Run both workflows over one PDF, print a comparison table
python -m app.services.evaluation.cli run path/to/paper.pdf

# Choose profile/mode and also write a JSON report
python -m app.services.evaluation.cli run paper.pdf \
    --profile researcher --mode deep_dive --json data/eval_report.json
```

Example output:

```
Document: paper  (profile=student, mode=quick_brief)

metric                        baseline   papercast
--------------------------------------------------
segments                             5           9
claims checked                       0           9
supported                            0           9
unsupported                          0           0
faithfulness                       0.0         1.0
retries                              0           0
latency (ms)                         0          25
approved                          True        True
```

The JSON report (`--json`) contains both `RunRecord`s and a `comparison` block,
written with `indent=2` to mirror the retrieval evaluation's output format.

## Reproduce / verify

```bash
# Unit tests for the metrics and both runners
python -m pytest tests/unit/test_evaluation_metrics.py tests/unit/test_evaluation_runners.py -v

# One real end-to-end run (ingests, indexes, runs both arms, writes JSON)
python -m app.services.evaluation.cli run "some-paper.pdf" --json data/eval_report.json
```

Output artifacts land under `backend/data/` (the repo's convention), alongside
`papercast.db` and `indexes/`.

## Known limitations (Phase 1)

- **The verifier is a stub.** `verification.verify_script` currently marks a
  segment `SUPPORTED` if it carries any evidence ids, and never produces
  `PARTIAL`. So today's numbers (for example baseline `0.0` vs. PaperCast `1.0`
  faithfulness) reflect "did the segment carry evidence ids," not real
  entailment. The harness is correct and ready; the *magnitude* of the
  baseline-vs-PaperCast gap becomes meaningful once the real NLI/LLM verifier
  lands. Do not over-read the current numbers.
- **Baseline faithfulness is `0.0` by construction** — it does no verification,
  so it has zero claims checked (0/0 is reported as 0.0). The baseline's value
  is its latency and its lack of evidence grounding, not a faithfulness score.
- **Cost is not tracked.** Generation and verification are deterministic stubs
  and TTS is the offline mock, so there is no spend to record. `cost_usd` is
  `null`; it is wired when hosted models arrive in Phase 2.
- **Single document per run.** Batch/corpus-level evaluation and statistical
  analysis across many papers are Phase 2.
