"""The index database: one SQLite file in WAL mode with a schema version in `meta`."""

import sqlite3
from pathlib import Path

from wscontext.store.paths import StorePaths

SCHEMA_VERSION = 6  # 6: decision rows in `decisions_fts`, not `docs_fts` (5: decisions, vectors; 4: documents, imported sessions; 3: session titles skip wrapper tags)

# exchanges indexed and the characters their prompts and replies hold; kept in `meta` under
# EXCHANGE_KEYS by every refresh that changes a session, read by the prompt brief
EXCHANGE_STATS = ("SELECT count(*), COALESCE(sum(length(prompt) + length(reply)), 0) "
                  "FROM docs_fts WHERE kind='session'")
EXCHANGE_KEYS = ("exchanges", "exchange_chars")

_SCHEMA = """
CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE sources(path TEXT PRIMARY KEY, size INTEGER NOT NULL, mtime_ns INTEGER NOT NULL,
                     digest TEXT NOT NULL);
CREATE TABLE sessions(session_id TEXT PRIMARY KEY, branch TEXT, author TEXT, started_at TEXT,
                      ended_at TEXT, ended_by TEXT, title TEXT NOT NULL DEFAULT '',
                      files TEXT NOT NULL DEFAULT '', commits TEXT NOT NULL DEFAULT '',
                      imported INTEGER NOT NULL DEFAULT 0);
CREATE TABLE commits(sha TEXT PRIMARY KEY, author TEXT, created_at TEXT, branch TEXT,
                     session_ids TEXT NOT NULL DEFAULT '', files TEXT NOT NULL DEFAULT '');
CREATE VIRTUAL TABLE docs_fts USING fts5(
    kind UNINDEXED, ref UNINDEXED, session_id UNINDEXED, turn UNINDEXED,
    prompt, reply, tools, message, tokenize='porter unicode61');
-- decision rows have their own table, so no ranking of the rest sees them; same columns as docs_fts
CREATE VIRTUAL TABLE decisions_fts USING fts5(
    kind UNINDEXED, ref UNINDEXED, session_id UNINDEXED, turn UNINDEXED,
    prompt, reply, tools, message, tokenize='porter unicode61');
CREATE TABLE decisions(id TEXT PRIMARY KEY, source TEXT NOT NULL, origin TEXT NOT NULL,
                       status TEXT NOT NULL, superseded_by TEXT, files TEXT NOT NULL DEFAULT '',
                       names TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '');
"""
# one float32 vector per chunk of a `docs_fts` row, or of a `decisions_fts` row when `kind` is
# 'decision' (`docid` is its rowid in that table); `digest` is the SHA-256 of
# the row's text. A vector whose row was deleted keeps its digest with `docid` NULL until
# `embed.embed_missing` reuses it for a row of the same text or drops it. Also run on every writer
# connection, so a schema-5 file made before the table existed gets it.
_VECTORS = """
CREATE TABLE IF NOT EXISTS vectors(docid INTEGER, chunk INTEGER NOT NULL, kind TEXT NOT NULL,
                                   ref TEXT NOT NULL, digest TEXT NOT NULL, vec BLOB);
CREATE INDEX IF NOT EXISTS vectors_docid ON vectors(docid);
CREATE INDEX IF NOT EXISTS vectors_ref ON vectors(kind, ref);
CREATE INDEX IF NOT EXISTS vectors_digest ON vectors(digest);
"""


class IndexUnavailable(Exception):
    """A read-only connection found no usable index file."""


def db_path(store: StorePaths) -> Path:
    return store.index / "history.db"


def _version(conn: sqlite3.Connection) -> int | None:
    try:
        row = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        return int(row[0]) if row else None
    except sqlite3.DatabaseError:
        return None


def _remove(path: Path) -> None:
    for suffix in ("", "-wal", "-shm"):
        try:
            Path(str(path) + suffix).unlink()
        except FileNotFoundError:
            pass


def _open(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path, timeout=30, isolation_level=None)
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


def connect(store: StorePaths, readonly: bool = False) -> sqlite3.Connection:
    """Open the index. A writer must hold `index/index.lock`; it recreates the file when the
    schema version differs. A read-only connection never waits on writers (WAL) and raises
    `IndexUnavailable` for a missing or mismatched file."""
    path = db_path(store)
    if readonly:
        if not path.is_file():
            raise IndexUnavailable(str(path))
        conn = _open(path)
        conn.execute("PRAGMA query_only=ON")
        if _version(conn) != SCHEMA_VERSION:
            conn.close()
            raise IndexUnavailable(f"{path}: schema version mismatch")
        return conn
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = _open(path)
    if _version(conn) != SCHEMA_VERSION:
        conn.close()
        _remove(path)
        conn = _open(path)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(_SCHEMA)
        conn.execute("INSERT INTO meta VALUES('schema_version', ?)", (str(SCHEMA_VERSION),))
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(_VECTORS)
    return conn


def detach_vectors(conn: sqlite3.Connection, kind: str, ref: str | None = None,
                   docids: list[int] | None = None) -> None:
    """Before `docs_fts` rows are deleted: their vectors (every row of `kind`, the rows of `ref`,
    or the rows `docids`) stop pointing at them, so a rowid SQLite hands out again never carries
    an old vector. Runs inside the caller's transaction."""
    if docids is not None:
        conn.executemany("UPDATE vectors SET docid = NULL WHERE docid = ? AND kind != 'decision'",
                         [(d,) for d in docids])
    elif ref is None:
        conn.execute("UPDATE vectors SET docid = NULL WHERE kind = ?", (kind,))
    else:
        conn.execute("UPDATE vectors SET docid = NULL WHERE kind = ? AND ref = ?", (kind, ref))
