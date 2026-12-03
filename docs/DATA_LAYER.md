# Data Layer

Owner: Manasa Sadhu · Phase 1

The data layer persists documents and episodes so uploads and generated
episodes survive a process restart. It lives behind the `store` interface that
the API (`app/api/routes.py`) and the orchestrator already call, so no other
stage changes when storage changes.

## What it stores

| Entity | Produced by | Persisted when |
|--------|-------------|----------------|
| `Document` (with chunks + source locations) | ingestion, on upload | `POST /api/documents` |
| `Episode` (script, plan, segments, audio, verification) | the pipeline, on generate | `POST /api/episodes` |

## Where it lives

A single local SQLite file:

```
backend/data/papercast.db
```

This is the same file the retrieval service uses for its `document_index`
table, so all local state is in one place. The path comes from
`Settings.data_dir` in `app/core/config.py` (`data_dir / "papercast.db"`).

## Design (hybrid)

One row per top-level entity. A few fields are promoted to real columns for
inspection and filtering; the full Pydantic object is stored as JSON in a
`data` column and reconstructed on read with `model_validate_json`. This gives a
faithful round-trip with minimal reconstruction code. Per-segment and per-claim
tables (the full Workbook ER diagram) are a Phase 2 concern.

### Schema (`app/services/db.py`)

```sql
CREATE TABLE document (
    document_id  TEXT PRIMARY KEY,
    filename     TEXT NOT NULL,
    uploaded_at  TEXT NOT NULL,     -- ISO-8601
    num_pages    INTEGER,
    data         TEXT NOT NULL      -- full Document JSON (incl. chunks)
);

CREATE TABLE episode (
    document_id  TEXT PRIMARY KEY REFERENCES document(document_id),
    approved     INTEGER NOT NULL,  -- mirrors script.approved (0/1)
    created_at   TEXT NOT NULL,
    data         TEXT NOT NULL      -- full Episode JSON
);
```

- `episode.document_id` is a foreign key to `document`, so an episode can only
  be saved after its document exists (which is always true in the real flow:
  upload persists the document before generation runs). `PRAGMA foreign_keys`
  is on.
- `document` is the table the retrieval service's `document_index` can point its
  foreign key at (see the note in `app/services/retrieval/index_store.py`).

## Interface (`app/services/store.py`)

Unchanged signatures — callers do not know the store is now SQLite:

```python
save_document(doc: Document) -> None
get_document(document_id: str) -> Document | None
save_episode(episode: Episode) -> None
get_episode(document_id: str) -> Episode | None
```

Re-saving the same id overwrites the previous row (`INSERT OR REPLACE`).

## Reproduce / verify

From `backend/` with the virtualenv active:

```bash
# 1. Run the data-layer unit tests (round-trip + restart durability)
python -m pytest tests/unit/test_store.py -v

# 2. End-to-end against a running server
uvicorn app.main:app --reload --port 8000      # in one terminal
#   then, in another:
curl -F "file=@some-paper.pdf;type=application/pdf" http://localhost:8000/api/documents
#   note the returned document_id, then:
curl -X POST http://localhost:8000/api/episodes \
     -H "Content-Type: application/json" \
     -d '{"document_id":"<id>","profile":"student","mode":"quick_brief"}'

# 3. Confirm both rows are on disk
python - <<'PY'
import sqlite3
c = sqlite3.connect("data/papercast.db"); c.row_factory = sqlite3.Row
print("documents:", [r["document_id"] for r in c.execute("SELECT document_id FROM document")])
print("episodes :", [(r["document_id"], r["approved"]) for r in c.execute("SELECT document_id, approved FROM episode")])
PY
```

Restarting the server and re-fetching `GET /api/episodes/<id>` returns the same
episode, which is the restart-durability guarantee.

## Reset

The database is local and disposable. To start clean:

```bash
rm -f backend/data/papercast.db
rm -rf backend/data/indexes            # also clears retrieval indexes
```

The tables are recreated automatically on the next connection.

## Known limitations (Phase 1)

- No SQL querying *inside* a script or claim; episodes are fetched whole by
  `document_id`. Fine for Phase 1 — no feature needs intra-episode queries.
- One episode per document (keyed by `document_id`); regenerating overwrites.
- Local single-process SQLite only. PostgreSQL + pgvector + object storage is
  Phase 2.
- Secrets (model/TTS keys) are never stored here; they live in the environment
  (`.env`), see `.env.example`.
