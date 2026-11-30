"""Freshness flags of decision records, worked out when they are shown (build plan D13).

`code-changed`: a file the record lists was changed by a commit made after the record's source
date. `code-gone`: a listed file is no longer in the working folder, or a listed name is no longer
defined in the code graph. One `git log` call covers every record shown. The graph is read as it
is on disk, never refreshed.
"""

import sqlite3

from wscontext.cli.data import parse_time
from wscontext.gitutil import GitError, git
from wscontext.graph import db as graph_db
from wscontext.graph import query
from wscontext.store.decisions import CurrentDecision
from wscontext.store.paths import StorePaths


def _changes(store: StorePaths, records: list[CurrentDecision]) -> list[tuple]:
    """(commit time, files) of the commits since the oldest source date that touched a listed file."""
    dated = [c.decision for c in records if c.decision.files and parse_time(c.decision.source_date)]
    if not dated:
        return []
    oldest = min(dated, key=lambda d: parse_time(d.source_date)).source_date
    files = sorted({f for d in dated for f in d.files})
    try:
        out = git("log", "--name-only", "--format=%x00%cI", f"--since={oldest}", "--", *files,
                  cwd=store.root)
    except (GitError, OSError):
        return []
    found = []
    for chunk in out.split("\0")[1:]:
        stamp, _, names = chunk.partition("\n")
        when = parse_time(stamp.strip())
        if when is not None:
            found.append((when, set(names.splitlines())))
    return found


def _defined(store: StorePaths, names: list[str]) -> dict[str, bool]:
    """Whether each name is defined in the graph; empty when there is no graph to ask."""
    if not names:
        return {}
    try:
        conn = graph_db.connect(store, readonly=True)
    except (graph_db.GraphUnavailable, sqlite3.Error, OSError):
        return {}
    try:
        return {n: query.name_count(conn, n.rsplit(".", 1)[-1]) > 0 for n in names}
    except sqlite3.Error:
        return {}
    finally:
        conn.close()


def flags(store: StorePaths, records: list[CurrentDecision]) -> dict[str, list[str]]:
    """Record ID to its flags, `code-changed` and `code-gone`, in that order; [] for a fresh one."""
    if not records:
        return {}
    changes = _changes(store, records)
    defined = _defined(store, sorted({n for c in records for n in c.decision.names}))
    out = {}
    for c in records:
        d, found = c.decision, []
        since = parse_time(d.source_date)
        if since is not None and any(when > since and set(d.files) & files for when, files in changes):
            found.append("code-changed")
        if any(not (store.root / f).exists() for f in d.files) \
                or any(defined.get(n) is False for n in d.names):
            found.append("code-gone")
        out[d.id] = found
    return out
