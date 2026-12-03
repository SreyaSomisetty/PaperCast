# Evaluation: Baseline vs. PaperCast

Owner: Manasa Sadhu · Phase 1

The evaluation harness runs the same document through two workflows and records
comparable per-run metrics, producing the artifact the Phase 1 completion
criteria call for: *"one baseline run and one PaperCast run are recorded."*

This is the **end-to-end** evaluation (upload → script). It is separate from
`app/services/retrieval/evaluation.py`, which measures retrieval quality on a
gold set.

**Chunking caveat.** The app ingests papers with the parser
(`app/services/document_understanding`). The retrieval gold set and its recall
numbers use the fixed reference chunker (`app/services/evaluation/eval_chunker.py`),
so those numbers describe the reference chunks, not the chunks the app serves.
Label retrieval results as reference-chunker results. Retrieval quality on the
app's own chunks has not been measured.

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
- **config.nli_model / config.nli_status** — PaperCast runs only. The NLI model id,
  and whether it was `loaded`, `failed`, `not_loaded` (no paraphrase needed it),
  or `unavailable` (offline scorer). The state is per process, so it can carry
  over from an earlier run in the same process.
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

Example output (from the earlier stub verifier; the numbers are out of date and
will change on re-run):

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

- **The verifier is partly implemented.** `verification.verify_script` splits each
  segment into sentences and checks each one against its cited passage. It
  checks numbers, names, negation, and qualifiers, and a claim can be
  `SUPPORTED`, `PARTIAL`, or `UNSUPPORTED`. Word-for-word quotes are supported
  without a model call. Paraphrases go to the local NLI cross-encoder
  (`cross-encoder/nli-deberta-v3-small`). The LLM judge is not built; it is
  deferred to Phase 2.
- **Faithfulness depends on the NLI model loading.** If the cross-encoder cannot
  load (for example, the first download fails), every paraphrased claim becomes
  `PARTIAL`, and faithfulness drops for reasons unrelated to the paper.
- **Claims are counted per sentence.** Earlier runs counted one claim per
  segment, so their "claims checked" and "faithfulness" values are not comparable
  with runs made after the change.
- **The example output below is out of date.** It was produced by the earlier
  stub verifier. Re-run the evaluation before quoting any numbers.
- **Baseline faithfulness is `0.0` by construction** — it does no verification,
  so it has zero claims checked (0/0 is reported as 0.0). The baseline's value
  is its latency and its lack of evidence grounding, not a faithfulness score.
- **Cost is not tracked.** Generation is a deterministic stub, verification runs
  a local NLI model with no paid API, and TTS is the offline mock, so there is no
  spend to record. `cost_usd` is `null`; it is wired when hosted models arrive in
  Phase 2.
- **Single document per run.** Batch/corpus-level evaluation and statistical
  analysis across many papers are Phase 2.
