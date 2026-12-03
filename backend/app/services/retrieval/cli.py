"""Retrieval debugging and evaluation from the command line.

Run from `backend/`:

    python -m app.services.retrieval.cli fetch
    python -m app.services.retrieval.cli chunks attention --grep BLEU
    python -m app.services.retrieval.cli search attention "28.4 BLEU" --explain
    python -m app.services.retrieval.cli inspect attention
    python -m app.services.retrieval.cli review --out gold_review.md
    python -m app.services.retrieval.cli eval --ablation

DOC is a document_id from the corpus manifest, or a path to any PDF. Papers are
split with the reference evaluation chunker by default; pass `--chunking parser`
to see what the app's ingestion parser produces. The evaluation chunker's ids exist
only for gold-set labels, so any command that uses it builds its indexes in a
temporary folder and never touches `data/indexes/`.
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from pathlib import Path

from app.core.config import get_retrieval_settings
from app.services.retrieval import build, embedder, evaluation, index_store, telemetry
from app.services.retrieval.corpus import (
    DEFAULT_CORPUS_DIR,
    DEFAULT_MANIFEST,
    chunks_fingerprint,
    fetch,
    file_sha256,
    load_document,
    load_manifest,
    resolve,
    save_manifest,
)
from app.services.retrieval.retrieve import explain

DEFAULT_GOLD = DEFAULT_MANIFEST.parent / "retrieval_gold.jsonl"

# The configurations compared in the spec's Table 21.
ABLATION = {
    "embedding-only": {"dense_weight": "1.0"},
    "bm25-only": {"dense_weight": "0.0"},
    "rrf": {"fusion": "rrf"},
    "no-section-title": {"embed_section_title": "false"},
    "no-section-filter": {"section_filter": "false"},
}
BGE = {
    "bge-small": {
        "embedding_model": "BAAI/bge-small-en-v1.5",
        "embedding_query_prefix": (
            "Represent this sentence for searching relevant passages: "
        ),
    }
}


def _out(text: str = "") -> None:
    sys.stdout.write(text + "\n")


def _short(text: str, width: int) -> str:
    flat = " ".join(text.split())
    return flat if len(flat) <= width else flat[: width - 1] + "…"


@contextmanager
def _settings(overrides: dict[str, str]) -> Iterator[None]:
    """Apply retrieval settings for one run, with indexes in a temporary folder."""
    saved = {k: v for k, v in os.environ.items() if k.startswith("PAPERCAST_RETRIEVAL_")}
    model_before = get_retrieval_settings().embedding_model
    with tempfile.TemporaryDirectory() as tmp:
        for key, value in {**overrides, "index_root": f"{tmp}/indexes"}.items():
            os.environ[f"PAPERCAST_RETRIEVAL_{key.upper()}"] = value
        get_retrieval_settings.cache_clear()
        index_store.clear_cache()
        if get_retrieval_settings().embedding_model != model_before:
            embedder.set_embedder(None)
        try:
            yield
        finally:
            for key in [k for k in os.environ if k.startswith("PAPERCAST_RETRIEVAL_")]:
                del os.environ[key]
            os.environ.update(saved)
            get_retrieval_settings.cache_clear()
            index_store.clear_cache()
            if get_retrieval_settings().embedding_model != model_before:
                embedder.set_embedder(None)


def _parse_config(text: str) -> tuple[str, dict[str, str]]:
    """'rrf' names a preset; 'dense_weight=0.5,fusion=rrf' is a custom config."""
    presets = {**ABLATION, **BGE}
    if text in presets:
        return text, presets[text]
    overrides = {}
    for part in text.split(","):
        key, sep, value = part.partition("=")
        if not sep:
            known = ", ".join(presets)
            raise SystemExit(f"Unknown config '{text}'. Use key=value or one of: {known}")
        overrides[key.strip()] = value.strip()
    return text, overrides


# --------------------------------------------------------------------------- #
# Commands
# --------------------------------------------------------------------------- #
def cmd_fetch(args: argparse.Namespace) -> int:
    manifest = load_manifest(args.manifest)
    for paper in manifest.papers:
        path = fetch(paper, args.corpus_dir)
        _out(f"{paper.document_id}: {path}")
        if args.record:
            paper.sha256 = file_sha256(path)
            paper.fingerprints = {
                chunking: chunks_fingerprint(
                    load_document(paper, args.corpus_dir, chunking)
                )
                for chunking in ("reference", "parser")
            }
    if args.record:
        save_manifest(manifest, args.manifest)
        _out(f"Recorded checksums and chunk fingerprints in {args.manifest}")
    return 0


def cmd_chunks(args: argparse.Namespace) -> int:
    """List chunks, for writing and checking gold-set labels."""
    document = resolve(args.doc, args.manifest, args.corpus_dir, args.chunking).document
    needle = args.grep.lower() if args.grep else None
    for chunk in document.chunks:
        if needle and needle not in chunk.text.lower():
            continue
        if args.section and chunk.location.section != args.section:
            continue
        where = f"p.{chunk.location.page} §{chunk.location.section} ¶{chunk.location.paragraph}"
        _out(f"{chunk.chunk_id}  {where}")
        _out(f"    {_short(chunk.text, args.width)}")
    return 0


def _warm_up() -> None:
    """Load the model and report it separately, so query times are warm times."""
    started = time.perf_counter()
    embedder.get_embedder().encode(["warm up"])
    _out(f"Model ready in {(time.perf_counter() - started) * 1000:.0f} ms")


def _sandboxed(args: argparse.Namespace):
    """Keep evaluation-chunker indexes out of the index the app serves.

    Indexes are keyed by document id, and a PDF given by path takes its id from
    the file name, so an index built from evaluation chunks could replace a live
    document's. Evaluation-chunker ids are for gold-set labels only; the app's
    evidence ids are the parser's. Only `--chunking parser` may use the real
    index folder, because it builds the same chunks the app does.
    """
    return _settings({}) if args.chunking == "reference" else nullcontext()


def cmd_search(args: argparse.Namespace) -> int:
    with _sandboxed(args):
        return _search(args)


def _search(args: argparse.Namespace) -> int:
    document = resolve(args.doc, args.manifest, args.corpus_dir, args.chunking).document
    _warm_up()
    build.ensure_index(document)  # a first-time build is not part of query time
    result = explain(document, args.query, k=args.k, sections=args.sections)
    _out(f"{len(result.passages)} passage(s), {result.candidates} candidates, "
         f"{result.latency_ms} ms")
    for passage in result.passages:
        _out(
            f"{passage.rank}. {passage.chunk_id}  score {passage.score:.3f} "
            f"(dense {passage.dense_score:.3f}, lexical {passage.lexical_score:.3f})  "
            f"p.{passage.page} §{passage.section_title}"
        )
        _out(f"    {_short(passage.text, args.width)}")
    if args.explain:
        _out()
        _out(f"{'chunk':<24}{'score':>7}{'dense':>7}{'lex':>7}  section?  outcome")
        for c in result.breakdown[: args.show]:
            _out(
                f"{c.chunk_id:<24}{c.score:>7.3f}{c.dense:>7.3f}{c.lexical:>7.3f}  "
                f"{'yes' if c.in_section else 'no':<8}  {c.outcome}"
            )
    return 0


def cmd_inspect(args: argparse.Namespace) -> int:
    with _sandboxed(args):
        return _inspect(args)


def _inspect(args: argparse.Namespace) -> int:
    resolved = resolve(args.doc, args.manifest, args.corpus_dir, args.chunking)
    document = resolved.document
    info = build.build_index(document, force=args.rebuild)
    _out(info.model_dump_json(indent=2))
    rows = build.select_rows(document)
    indexed = {c.chunk_id for c in rows}
    excluded = [c for c in document.chunks if c.chunk_id not in indexed]
    _out(f"\nExcluded ({len(excluded)}): empty text or a references section")
    for chunk in excluded[: args.show]:
        _out(f"  {chunk.chunk_id} §{chunk.location.section}: {_short(chunk.text, 70)}")
    _out("\nLongest chunks:")
    for chunk in sorted(rows, key=lambda c: len(c.text.split()), reverse=True)[:5]:
        _out(f"  {chunk.chunk_id}: {len(chunk.text.split())} words")
    recorded = resolved.paper and resolved.paper.fingerprints.get(args.chunking)
    if recorded:
        same = recorded == chunks_fingerprint(document)
        _out(f"\nChunks match the manifest fingerprint: {'yes' if same else 'NO'}")
    return 0


def _check_labels(
    queries: list[evaluation.GoldQuery], documents: dict, manifest, chunking: str
) -> list[str]:
    """Return problems that make the scores meaningless."""
    problems = []
    for document_id, document in documents.items():
        recorded = manifest.get(document_id).fingerprints.get(chunking)
        if recorded is None:
            problems.append(f"{document_id}: no {chunking} fingerprint in the manifest")
        elif recorded != chunks_fingerprint(document):
            problems.append(
                f"{document_id}: the {chunking} chunker now splits this paper "
                "differently, so labeled chunk ids may point at other text. "
                "Re-check its labels, then run `fetch --record`."
            )
    for q in queries:
        known = {c.chunk_id for c in documents[q.document_id].chunks}
        missing = sorted(set(q.relevant) - known)
        if missing:
            problems.append(f"{q.qid}: labeled chunks not in the paper: {missing}")
    return problems


def cmd_review(args: argparse.Namespace) -> int:
    """Write a sheet for checking labels: each query beside its labeled passages."""
    queries = evaluation.load_gold(args.gold)
    manifest = load_manifest(args.manifest)
    documents = {
        p.document_id: load_document(p, args.corpus_dir, args.chunking)
        for p in manifest.papers
        if any(q.document_id == p.document_id for q in queries)
    }
    lines = [
        "# Gold-set review",
        "",
        "Grade 2: the passage directly supports the query. Grade 1: related context.",
        'Fix any grade in the gold file, then set "verified": true on the query.',
    ]
    for q in queries:
        chunks = {c.chunk_id: c for c in documents[q.document_id].chunks}
        status = "verified" if q.verified else "NOT VERIFIED"
        lines += ["", f"## {q.qid} ({q.type}, {status})", "", f"**Query:** {q.query}"]
        if q.sections:
            lines.append(f"**Sections:** {', '.join(q.sections)}")
        if q.note:
            lines.append(f"**Note:** {q.note}")
        for chunk_id, grade in sorted(q.relevant.items(), key=lambda x: (-x[1], x[0])):
            chunk = chunks[chunk_id]
            where = f"p.{chunk.location.page}, {chunk.location.section}"
            lines += ["", f"- **Grade {grade}** `{chunk_id}` ({where})", "",
                      f"  > {' '.join(chunk.text.split())}"]
    args.out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    _out(f"Wrote {len(queries)} queries to {args.out}")
    return 0


def cmd_eval(args: argparse.Namespace) -> int:
    queries = evaluation.load_gold(args.gold)
    unverified = [q for q in queries if not q.verified]
    if not args.include_unverified:
        queries = [q for q in queries if q.verified]
    if not queries:
        _out(f"No verified queries in {args.gold}. {len(unverified)} are unverified; "
             "check their labels and set \"verified\": true, or pass "
             "--include-unverified to score drafts.")
        return 1

    manifest = load_manifest(args.manifest)
    documents = {
        document_id: load_document(
            manifest.get(document_id), args.corpus_dir, args.chunking
        )
        for document_id in sorted({q.document_id for q in queries})
    }
    problems = _check_labels(queries, documents, manifest, args.chunking)
    if problems and not args.allow_changed_chunks:
        _out("Cannot score these labels:")
        for problem in problems:
            _out(f"  - {problem}")
        return 1

    configs = [("default", {})] + [_parse_config(c) for c in args.compare]
    if args.ablation:
        configs += list(ABLATION.items())
    if args.with_bge:
        configs += list(BGE.items())

    if args.include_unverified and unverified:
        _out(f"Note: {len(unverified)} unverified (draft) queries are included.\n")
    reports = []
    for label, overrides in configs:
        with _settings(overrides):
            telemetry.reset()
            results = evaluation.evaluate(queries, documents, k=args.k)
            stats = telemetry.query_stats()
        reports.append(evaluation.to_json(label, args.k, results))
        _out(f"== {label} {overrides or ''}")
        _out(f"{'group':<24}{'n':>4}{f'R@{args.k}':>8}{'MRR@10':>8}{'nDCG@10':>9}")
        for s in evaluation.summarize(results):
            recall = "n/a" if s.recall is None else f"{s.recall:.3f}"
            _out(f"{s.group:<24}{s.queries:>4}{recall:>8}{s.mrr:>8.3f}{s.ndcg:>9.3f}")
        _out(
            f"latency p50 {stats.get('retrieve_latency_ms_p50', 0)} ms, "
            f"p95 {stats.get('retrieve_latency_ms_p95', 0)} ms; "
            f"empty {stats.get('queries_empty', 0)}, below min_score "
            f"{stats.get('queries_below_min_score', 0)} of {stats.get('queries_total', 0)}"
        )
        if args.misses:
            for r in results:
                if r.recall is not None and r.recall < 1:
                    _out(f"  miss {r.query.qid}: R={r.recall:.2f} got {r.ranked[: args.k]}")
        _out()

    if args.json:
        evaluation.write_json(args.json, reports)
        _out(f"Wrote {args.json}")
    return 0


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #
def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.services.retrieval.cli",
        description="Retrieval debugging and evaluation.",
    )
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--corpus-dir", type=Path, default=DEFAULT_CORPUS_DIR)
    parser.add_argument("--width", type=int, default=110, help="text column width")
    parser.add_argument(
        "--verbose", action="store_true", help="show retrieval log events"
    )
    parser.add_argument(
        "--chunking",
        choices=["reference", "parser"],
        default="reference",
        help="reference: the evaluation chunker (default); parser: the app's parser",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    fetch_cmd = commands.add_parser("fetch", help="download the corpus papers")
    fetch_cmd.add_argument(
        "--record",
        action="store_true",
        help="save checksums and chunk fingerprints into the manifest",
    )
    fetch_cmd.set_defaults(run=cmd_fetch)

    chunks = commands.add_parser("chunks", help="list chunks, for labeling")
    chunks.add_argument("doc")
    chunks.add_argument("--grep", help="only chunks containing this text")
    chunks.add_argument("--section", help="only chunks in this section")
    chunks.set_defaults(run=cmd_chunks)

    search = commands.add_parser("search", help="run one query")
    search.add_argument("doc")
    search.add_argument("query")
    search.add_argument("--k", type=int, default=None)
    search.add_argument("--sections", nargs="+")
    search.add_argument("--explain", action="store_true", help="score every candidate")
    search.add_argument("--show", type=int, default=15, help="candidates to list")
    search.set_defaults(run=cmd_search)

    inspect = commands.add_parser("inspect", help="index details for a document")
    inspect.add_argument("doc")
    inspect.add_argument("--rebuild", action="store_true", help="force a rebuild")
    inspect.add_argument("--show", type=int, default=10)
    inspect.set_defaults(run=cmd_inspect)

    review = commands.add_parser("review", help="write a sheet for checking labels")
    review.add_argument("--gold", type=Path, default=DEFAULT_GOLD)
    review.add_argument("--out", type=Path, default=Path("gold_review.md"))
    review.set_defaults(run=cmd_review)

    evaluate = commands.add_parser("eval", help="score the gold set")
    evaluate.add_argument("--gold", type=Path, default=DEFAULT_GOLD)
    evaluate.add_argument("--k", type=int, default=5)
    evaluate.add_argument(
        "--compare",
        nargs="+",
        default=[],
        metavar="CONFIG",
        help="extra configs: a preset name, or key=value[,key=value]",
    )
    evaluate.add_argument("--ablation", action="store_true", help="add Table 21 configs")
    evaluate.add_argument("--with-bge", action="store_true", help="add bge-small")
    evaluate.add_argument("--include-unverified", action="store_true")
    evaluate.add_argument("--allow-changed-chunks", action="store_true")
    evaluate.add_argument("--misses", action="store_true", help="list imperfect queries")
    evaluate.add_argument("--json", type=Path, help="also write results as JSON")
    evaluate.set_defaults(run=cmd_eval)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    # Log events are JSON lines for the server's logs; on a terminal they get in
    # the way of the output unless asked for.
    logging.getLogger("papercast.retrieval").setLevel(
        logging.DEBUG if args.verbose else logging.ERROR
    )
    return args.run(args)


if __name__ == "__main__":
    sys.exit(main())
