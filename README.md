# PaperCast

**An Interactive, Evidence-Grounded Audio Learning Assistant**

PaperCast turns academic PDFs into conversational, evidence-grounded audio that
listeners can interrupt, question, and navigate. Every factual claim is traced
back to the source and verified before audio is rendered.

> CMPE 295A — Asha Vinodhini Vijayan, Gayathri Rukmadhavan, Manasa Sadhu, Sreya
> Somisetty. Advisor: Prof. Chandrasekar Vuppalapati.

---

## Current status

PaperCast is a Phase 1 prototype. Stages are being replaced one at a time, so
some are real and others still return placeholder data.

| Area | Status |
|------|--------|
| Orchestration loop, planner, script generator | Working, deterministic (no LLM yet) |
| Evidence retrieval | Working: hybrid FAISS + BM25 search |
| Library and Listening screens | Working against mock data |
| Frontend connected to backend | **Not yet** (see below) |
| Document extraction, claim verification, speech, persistence | Stubs, marked `TODO(owner)` |

**The frontend runs in mock mode for now.** It needs document status and
episode view endpoints that the backend does not have yet, so with mocks off
the flow stops after upload. See [`docs/API.md`](docs/API.md) for the endpoints
and shapes it expects. Fields marked "proposed" still need team agreement.

## Repo layout

```
PaperCast/
├── backend/                FastAPI service
│   ├── app/
│   │   ├── api/            REST + WebSocket routes
│   │   ├── core/           config, shared schemas
│   │   ├── orchestration/  Plan → Execute → Evaluate → Retry loop
│   │   ├── schemas/        retrieval-only types and error codes
│   │   └── services/       one module per core service
│   │       └── retrieval/  index build, hybrid ranking, index store
│   ├── tests/
│   └── requirements.txt
├── frontend/               Next.js (React) web client
│   ├── app/                routes: / (Library), /listen/[episodeId] (Listening)
│   ├── components/         library/, listening/, common/
│   ├── lib/                API client, polling, state machine, view model, audio sync
│   ├── mocks/              Mock Service Worker handlers and fixture episodes
│   ├── tests/              unit/ (Vitest), e2e/ (Playwright)
│   └── types/              API and view-model types
└── docs/                   architecture notes + the feature split
```

## Architecture (from the workbook)

Layered, service-oriented, with an agentic orchestrator at the center:

| Layer | Responsibility | Planned tech |
|-------|----------------|--------------|
| Presentation | upload, pick profile/mode, listen, ask, trace claims | Next.js / React |
| API & session | REST + WebSocket, session state, background jobs | FastAPI, Redis, Celery |
| Orchestration | Plan → Execute → Evaluate → Retry loop | LangGraph |
| Core services | extract, retrieve, generate, verify, adapt, visual→audio, speech | PyMuPDF, FAISS, LLM, NLI, TTS, Whisper |
| Data & eval | storage + per-run metrics | SQLite/FAISS → Postgres/pgvector/S3 |

See [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) and
[`docs/FEATURE_SPLIT.md`](docs/FEATURE_SPLIT.md).

## Getting started

### Backend

```bash
cd backend
python3.11 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload
```

Use Python 3.11. The requirements include torch, so the install is large, and
the first upload downloads the embedding model.

API docs at http://localhost:8000/docs

### Frontend

```bash
cd frontend
npm install
cp .env.local.example .env.local
npm run dev
```

UI at http://localhost:3000. If that port is taken, use
`npm run dev -- --port 3001`.

The example file turns on mock mode, so no backend is needed. In mock mode:

- Upload any file that is a real PDF. Its contents are ignored, and every
  episode uses the same fixture script.
- A filename containing `scan` shows a failed document, and one containing
  `unverifiable` shows a failed run.
- Audio is silent placeholder audio.
- Refreshing the page clears the mock data.

Settings are in [`frontend/.env.local.example`](frontend/.env.local.example). To
call a backend directly, set `NEXT_PUBLIC_USE_MOCKS=false`. If the UI is not on
port 3000, add its origin to `CORS_ORIGINS` in `backend/.env`.

## Running the tests

```bash
# Backend: offline, using a fake embedder
cd backend
python -m pytest

# Frontend
cd frontend
npm test                          # unit tests
npx playwright install chromium   # first time only
npm run e2e                       # browser tests with accessibility checks
```

## Evidence retrieval

`retrieval.retrieve(document, query, k, sections)` returns ranked
`EvidencePassage` objects. `document` is a `Document` or a document id held by
the store. Scores are calibrated between 0 and 1, and an empty list means
nothing matched. Callers apply their own minimum score.

- Passages from `sections` are taken first, and other sections fill any
  remaining slots.
- An index is built on upload, and rebuilt automatically if the chunks or the
  model change.
- Index files are written under `backend/data/indexes/`.
- Queries over 200 characters are shortened at a word boundary.
- Settings are in `RetrievalSettings` in `backend/app/core/config.py`. Override
  them with `PAPERCAST_RETRIEVAL_<KEY>`, for example
  `PAPERCAST_RETRIEVAL_K=6`.

**Import faiss only through `embedder.load_faiss()`.** Importing it before torch
makes the first model encode segfault on Apple Silicon, which kills the server.

### Evaluating retrieval

The command-line tool searches papers and scores the labeled gold set. Run it
from `backend/`:

```bash
python -m app.services.retrieval.cli fetch                     # download the corpus
python -m app.services.retrieval.cli search attention "28.4 BLEU" --explain
python -m app.services.retrieval.cli chunks attention --grep BLEU
python -m app.services.retrieval.cli eval --ablation           # Recall@5, MRR@10, nDCG@10
```

- **Corpus:** `backend/tests/fixtures/retrieval_papers.json` lists the papers
  with checksums. The PDFs download to `backend/data/corpus/` and are not
  committed.
- **Gold set:** `backend/tests/fixtures/retrieval_gold.jsonl`. A query counts
  only once `"verified": true`, which means a person has read every labeled
  passage. Pass `--include-unverified` to score drafts.
- **Chunking:** papers are split with a fixed evaluation chunker
  (`app/services/evaluation/eval_chunker.py`), so the score measures retrieval, not the ingestion
  parser, and labels stay valid when the parser changes. Pass
  `--chunking parser` to see what the app's parser produces instead.
- **Changed chunks:** if a chunker changes how it splits a paper, the chunk ids
  in the labels can point at other text. The evaluation refuses to score until
  the labels are re-checked and `fetch --record` updates the fingerprints.
- **Debug endpoint:** set `PAPERCAST_DEBUG_API=true` to enable
  `GET /api/documents/{id}/search?q=...`, which returns the same score
  breakdown as `search --explain`.

Functional tests with the real model are skipped by default. Run them with
`PAPERCAST_FUNCTIONAL=1 python -m pytest tests/functional`.

## How the team splits work

Each core service in `backend/app/services/` has a typed input/output contract.
Pick one that is still marked `TODO`, replace it, and keep the interface stable
so the rest of the system keeps working. See
[`docs/FEATURE_SPLIT.md`](docs/FEATURE_SPLIT.md) for suggested ownership.
