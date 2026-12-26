"""Start the graph worker, and tell whether the graph needs it. Standard library only: the hook
path runs this.

A claim file stands for the worker, from its start until its refresh is done. While it is there no
start adds a second worker: the one that is there looks at `HEAD` after it gives up the claim.
"""

import logging
import sqlite3
from pathlib import Path

from wscontext.gitutil import GitError, git
from wscontext.graph import db
from wscontext.store.locks import FileLock, LockTimeout
from wscontext.store.paths import StorePaths

log = logging.getLogger(__name__)

WORKER = "wscontext.graph.worker"
# a claim this old is from a worker that died, or from a build so long that the graph lock guards it
CLAIM_STALE_SECONDS = 60
# how long a hook waits for a graph that is locked
READ_TIMEOUT = 0.2


def claim_path(store: StorePaths) -> Path:
    return store.index / "graph.worker"


def claim(store: StorePaths) -> bool:
    """Take the claim. False when a worker already has it."""
    try:
        FileLock(claim_path(store), stale_after=CLAIM_STALE_SECONDS, timeout=0).__enter__()
    except LockTimeout:
        return False
    return True


def release(store: StorePaths) -> None:
    claim_path(store).unlink(missing_ok=True)


def start_worker(store: StorePaths) -> bool:
    """Start the graph worker unless one is there already. False when it could not start: the next
    start or the next graph command carries on. Never raises."""
    from wscontext.capture import worker  # loads the capture modules only when a worker starts

    try:
        if not claim(store):
            return True
        try:
            worker.spawn_worker(["refresh", str(store.root)], store.root, module=WORKER)
        except BaseException:
            release(store)
            raise
    except Exception as e:
        log.warning("graph: starting the graph worker failed: %s", e)
        return False
    return True


def usable(store: StorePaths) -> bool:
    """Whether there is a graph of the current format."""
    try:
        db.connect(store, readonly=True, timeout=READ_TIMEOUT).close()
    except (db.GraphUnavailable, sqlite3.Error):
        return False
    return True


def head(store: StorePaths) -> str | None:
    try:
        return git("rev-parse", "--verify", "-q", "HEAD", cwd=store.root).strip()
    except GitError:
        return None


def behind(store: StorePaths, conn: sqlite3.Connection) -> bool:
    """Whether the graph was last completed at another commit than `HEAD`, or never. Edits that
    are not committed do not count."""
    row = conn.execute("SELECT value FROM meta WHERE key='cochange_head'").fetchone()
    return head(store) != (row[0] if row else None)
