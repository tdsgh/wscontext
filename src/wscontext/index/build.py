"""Build and refresh the index from the store's redacted `raw/` and `records/`.

Sources are keyed by store path with size, mtime and SHA-256; a session whose transcript or
record changed is re-indexed whole in one transaction, so re-running is idempotent.
"""

import hashlib
import json
import logging
import os
import re
import sqlite3
import tempfile
from collections.abc import Callable
from pathlib import Path

from wscontext.adapters.base import Turn, UserWords
from wscontext.adapters.claude_code import ClaudeCodeAdapter, is_clear, prompt_without_wrappers
from wscontext.capture.state import parse_time
from wscontext.gitutil import GitError, git, git_bytes
from wscontext.history import branch as history
from wscontext.index.db import EXCHANGE_KEYS, EXCHANGE_STATS, connect, db_path, detach_vectors
from wscontext.index.reasons import (EARLIER_COMMITS, RULE_VERSION, Commit, Quote, choose,
                                     commit_terms)
from wscontext.store.locks import FileLock, LockTimeout
from wscontext.store.paths import StorePaths, is_safe_name
from wscontext.store.records import (RecordError, read_checkpoint, read_session)

log = logging.getLogger(__name__)

TITLE_CHARS = 80
LOCK_STALE_SECONDS = 600
TOGETHER_SECONDS = 60  # commits of a session no further apart were made together
_RAW_MAIN = re.compile(r"raw/sessions/\d{4}-\d\d-\d\d-(?P<sid>[^/]+)\.jsonl")


def _lock(store: StorePaths, timeout: float) -> FileLock:
    return FileLock(store.index / "index.lock", stale_after=LOCK_STALE_SECONDS, timeout=timeout)


def _branch_paths(store: StorePaths) -> list[str]:
    tip = history.read_tip(store)
    if tip is None:
        return []
    try:
        return list(history.ls_blobs(store, tip))
    except GitError:
        return []


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class _Sources:
    """The `sources` table: which files, at which size and content, are already indexed."""

    def __init__(self, conn: sqlite3.Connection):
        self.rows = {p: (s, m, d) for p, s, m, d in conn.execute(
            "SELECT path, size, mtime_ns, digest FROM sources")}

    def check(self, store: StorePaths, key: str, data_fn: Callable[[], bytes | None] | None = None
              ) -> tuple[str, tuple[int, int, str] | None, bytes | None]:
        """Compare a source with its row: ("same"|"changed"|"gone"|"pruned", new row, data).
        "pruned" is a raw file missing locally that was indexed before: its rows stay."""
        path = store.local.joinpath(*key.split("/"))
        old = self.rows.get(key)
        try:
            st = path.stat()
        except FileNotFoundError:
            if old is not None:
                return "pruned", None, None
            data = data_fn() if data_fn else None
            if data is None:
                return "gone", None, None
            return "changed", (len(data), 0, _sha256(data)), data
        if old and old[0] == st.st_size and old[1] == st.st_mtime_ns:
            return "same", None, None
        data = path.read_bytes()
        row = (len(data), st.st_mtime_ns, _sha256(data))
        if old and old[2] == row[2]:
            return "touched", row, None
        return "changed", row, data


def _exchange_docs(turns: list[Turn], subagent: bool) -> list[tuple]:
    docs = []
    for t in turns:
        prompt = next((i.text for i in t.items if i.kind == "prompt"), "")
        if is_clear(prompt):
            prompt = ""
        reply = "\n".join(i.text for i in t.items if i.kind == "text" and i.text)
        tools = "\n".join(i.text for i in t.items if i.kind == "tool_call" and i.text)
        if prompt or reply or tools:
            docs.append((None if subagent else t.index, prompt, reply, tools))
    return docs


def _parse(data: bytes, sidechain: bool):
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "t.jsonl"
        path.write_bytes(data)
        return ClaudeCodeAdapter().parse(path, sidechain=sidechain)


def _title(turns: list[Turn]) -> str:
    for t in turns:
        text = next((i.text for i in t.items if i.kind == "prompt"), "")
        first = prompt_without_wrappers(text)
        if first and not is_clear(text):
            return first[:TITLE_CHARS]
    return ""


def _session_keys(store: StorePaths, session_id: str, known: set[str], branch_paths
                  ) -> tuple[list[str], list[str]]:
    """(raw main copies, subagent copies) as store-relative keys: local, indexed or on the branch."""
    main_re = re.compile(rf"raw/sessions/\d{{4}}-\d\d-\d\d-{re.escape(session_id)}\.jsonl")
    sub_prefix = f"raw/subagents/{session_id}/"
    keys = {k for k in known if main_re.fullmatch(k) or k.startswith(sub_prefix)}
    for p in sorted((store.raw / "sessions").glob(f"????-??-??-{session_id}.jsonl")):
        keys.add(f"raw/sessions/{p.name}")
    for p in sorted((store.raw / "subagents" / session_id).glob("*.jsonl")):
        keys.add(f"{sub_prefix}{p.name}")
    if not any(main_re.fullmatch(k) for k in keys):  # nothing local or indexed: look at the branch
        keys |= {k for k in branch_paths() if main_re.fullmatch(k) or k.startswith(sub_prefix)}
    main = sorted(k for k in keys if k.startswith("raw/sessions/"))
    return main, sorted(k for k in keys if k.startswith(sub_prefix))


def _put_sources(conn, rows: dict[str, tuple[int, int, str]]) -> None:
    conn.executemany("INSERT OR REPLACE INTO sources VALUES(?, ?, ?, ?)",
                     [(k, *v) for k, v in rows.items()])


def _drop_session(conn: sqlite3.Connection, session_id: str, known: set[str]) -> None:
    # deleted, not detached: nothing derived from a removed session's text stays for reuse
    conn.execute("DELETE FROM vectors WHERE kind='session' AND ref=?", (session_id,))
    conn.execute("DELETE FROM docs_fts WHERE kind='session' AND ref=?", (session_id,))
    conn.execute("DELETE FROM sessions WHERE session_id=?", (session_id,))
    conn.execute("DELETE FROM reasons WHERE session_id=?", (session_id,))
    gone = [k for k in known if k == f"records/sessions/{session_id}.json"
            or re.fullmatch(rf"raw/sessions/\d{{4}}-\d\d-\d\d-{re.escape(session_id)}\.jsonl", k)
            or k.startswith(f"raw/subagents/{session_id}/")]
    conn.executemany("DELETE FROM sources WHERE path=?", [(k,) for k in gone])


def _index_one(store: StorePaths, conn: sqlite3.Connection, sources: _Sources, session_id: str,
               branch_paths) -> bool:
    """Index one session if any source changed. True when anything was written."""
    rec_key = f"records/sessions/{session_id}.json"
    status, rec_row, _ = sources.check(store, rec_key)
    if status == "gone":
        if not conn.execute("SELECT 1 FROM sessions WHERE session_id=?", (session_id,)).fetchone():
            return False
        conn.execute("BEGIN IMMEDIATE")
        _drop_session(conn, session_id, set(sources.rows))
        conn.execute("COMMIT")
        return True
    try:
        record = read_session(store, session_id)
    except (OSError, RecordError) as e:
        log.warning("index: unreadable session record %s: %s", session_id, e)
        return False
    # imported here: the hook path loads this module, and only `cli.output` of the cli package
    from wscontext.cli.data import had_prompt
    main_keys, sub_keys = _session_keys(store, session_id, set(sources.rows), branch_paths)
    new_rows: dict[str, tuple[int, int, str]] = {}
    if rec_row:
        new_rows[rec_key] = rec_row
    changed = status == "changed" or not conn.execute(
        "SELECT 1 FROM sessions WHERE session_id=?", (session_id,)).fetchone()
    loaded: dict[str, bytes] = {}
    for key in main_keys + sub_keys:
        st, row, data = sources.check(store, key, lambda k=key: history.read_blob(store, k))
        if row:
            new_rows[key] = row
        if st == "changed":
            changed = True
            loaded[key] = data
    if not changed and not new_rows:
        return False

    docs: list[tuple] = []
    title: str | None = None
    if any(k in loaded for k in main_keys + sub_keys):
        # a changed transcript: rebuild every exchange from all copies still readable
        for key in main_keys + sub_keys:
            path = store.local.joinpath(*key.split("/"))
            data = loaded.get(key)
            if data is None and path.is_file():
                data = path.read_bytes()
            if data is None:
                data = history.read_blob(store, key)
            if data is None:
                continue
            is_sub = key in sub_keys
            parsed = _parse(data, sidechain=is_sub)
            if not parsed.supported:
                continue
            docs += _exchange_docs(parsed.turns, subagent=is_sub)
            if not is_sub and title is None:
                title = _title(parsed.turns)
        if not had_prompt(store, record):
            docs = []
    conn.execute("BEGIN IMMEDIATE")
    try:
        if docs or loaded:
            detach_vectors(conn, "session", session_id)
            conn.execute("DELETE FROM docs_fts WHERE kind='session' AND ref=?", (session_id,))
            conn.executemany(
                "INSERT INTO docs_fts(kind, ref, session_id, turn, prompt, reply, tools, message) "
                "VALUES('session', ?, ?, ?, ?, ?, ?, '')",
                [(session_id, session_id, *d) for d in docs])
        conn.execute(
            "INSERT INTO sessions(session_id, branch, author, started_at, ended_at, ended_by, "
            "title, files, imported) VALUES(?,?,?,?,?,?,COALESCE(?, ''),?,?) "
            "ON CONFLICT(session_id) DO UPDATE SET branch=excluded.branch, "
            "author=excluded.author, started_at=excluded.started_at, ended_at=excluded.ended_at, "
            "ended_by=excluded.ended_by, files=excluded.files, imported=excluded.imported, "
            "title=COALESCE(?, sessions.title)",
            (session_id, record.branch, record.author, record.started_at, record.ended_at,
             getattr(record, "ended_by", None), title, "\n".join(record.files_touched),
             int(record.imported_at is not None), title))
        _put_sources(conn, new_rows)
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    return True


def _commit_messages(store: StorePaths, shas: list[str]) -> dict[str, str]:
    """Messages of the SHAs present locally, in two batched Git calls."""
    if not shas:
        return {}
    try:
        checked = git("cat-file", "--batch-check", cwd=store.root, input="\n".join(shas) + "\n")
    except GitError:
        return {}
    present = [line.split()[0] for line in checked.splitlines()
               if len(line.split()) >= 2 and line.split()[1] == "commit"]
    if not present:
        return {}
    try:
        out = git("log", "--no-walk=unsorted", "--stdin", "--format=%H%x00%B%x01",
                  cwd=store.root, input="\n".join(present) + "\n")
    except GitError:
        return {}
    msgs = {}
    for chunk in out.split("\x01"):
        sha, _, body = chunk.strip("\n").partition("\0")
        if sha:
            msgs[sha.strip()] = body.strip()
    return msgs


def _index_commits(store: StorePaths, conn: sqlite3.Connection, sources: _Sources,
                   only_session: str | None) -> tuple[int, int, int]:
    """Returns (indexed, removed, pending)."""
    directory = store.records / "checkpoints"
    on_disk = {p.stem for p in directory.glob("*.json")} if directory.is_dir() else set()
    rows: dict[str, tuple[int, int, str]] = {}
    records = {}
    for sha in sorted(on_disk):
        key = f"records/checkpoints/{sha}.json"
        st, row, _ = sources.check(store, key)
        have = conn.execute("SELECT 1 FROM commits WHERE sha=?", (sha,)).fetchone()
        if have and st in ("same", "touched"):
            if row:
                rows[key] = row  # same content, new mtime
            continue
        try:
            rec = read_checkpoint(store, sha)
        except (OSError, RecordError):
            continue
        if only_session and only_session not in rec.session_ids:
            continue
        records[sha] = rec
        if row:
            rows[key] = row
    messages = _commit_messages(store, list(records))
    removed = 0
    gone = [] if only_session else [
        r[0] for r in conn.execute("SELECT sha FROM commits") if r[0] not in on_disk]
    conn.execute("BEGIN IMMEDIATE")
    try:
        for sha in gone:
            detach_vectors(conn, "commit", sha)
            conn.execute("DELETE FROM docs_fts WHERE kind='commit' AND ref=?", (sha,))
            conn.execute("DELETE FROM commits WHERE sha=?", (sha,))
            conn.execute("DELETE FROM sources WHERE path=?", (f"records/checkpoints/{sha}.json",))
            removed += 1
        indexed = 0
        for sha, rec in records.items():
            if sha not in messages:
                continue  # not in this clone yet: retried next time
            detach_vectors(conn, "commit", sha)
            conn.execute("DELETE FROM docs_fts WHERE kind='commit' AND ref=?", (sha,))
            conn.execute(
                "INSERT INTO docs_fts(kind, ref, session_id, turn, prompt, reply, tools, message)"
                " VALUES('commit', ?, ?, NULL, '', '', '', ?)",
                (sha, rec.session_ids[0] if rec.session_ids else "", messages[sha]))
            conn.execute(
                "INSERT INTO commits(sha, author, created_at, session_ids) VALUES(?,?,?,?) "
                "ON CONFLICT(sha) DO UPDATE SET author=excluded.author, "
                "created_at=excluded.created_at, session_ids=excluded.session_ids",
                (sha, rec.author, rec.created_at, "\n".join(rec.session_ids)))
            indexed += 1
        _put_sources(conn, {k: v for k, v in rows.items()
                            if k.split("/")[-1][:-5] in messages
                            or k.split("/")[-1][:-5] not in records})
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    pending = len([s for s in records if s not in messages])
    return indexed, removed, pending


def _link(conn: sqlite3.Connection) -> None:
    """Derive each commit's branch and files and each session's commit list from the rows."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        by_session: dict[str, list[str]] = {}
        for sha, sids, in conn.execute("SELECT sha, session_ids FROM commits ORDER BY created_at, sha"):
            files: set[str] = set()
            branch = None
            for sid in filter(None, sids.split("\n")):
                by_session.setdefault(sid, []).append(sha)
                row = conn.execute("SELECT branch, files FROM sessions WHERE session_id=?",
                                   (sid,)).fetchone()
                if row:
                    branch = branch or row[0]
                    files.update(f for f in row[1].split("\n") if f)
            conn.execute("UPDATE commits SET branch=?, files=? WHERE sha=?",
                         (branch, "\n".join(sorted(files)), sha))
        for sid, in conn.execute("SELECT session_id FROM sessions").fetchall():
            conn.execute("UPDATE sessions SET commits=? WHERE session_id=?",
                         ("\n".join(by_session.get(sid, [])), sid))
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def _dates(store: StorePaths, shas: list[str]) -> dict[str, str]:
    """The author date of each commit this clone has."""
    out = git("log", "--ignore-missing", "--no-walk=unsorted", "--no-show-signature", "--stdin",
              "--format=%H %aI", cwd=store.root, input="".join(f"{s}\n" for s in shas))
    return dict(line.split(" ", 1) for line in out.splitlines())


def _read_commits(store: StorePaths, dates: dict[str, str], shas: list[str]) -> dict[str, Commit]:
    """Message and paths of commits. A merge's paths are those that differ from every side."""
    out = git_bytes("-c", "log.showRoot=true", "log", "--no-walk=unsorted", "--no-show-signature",
                    "-z", "--no-renames", "--name-only", "--diff-merges=combined", "--stdin",
                    "--format=%x01%H%x02%B%x02", cwd=store.root,
                    input="".join(f"{s}\n" for s in shas).encode())
    found = {}
    for chunk in out.split(b"\x01")[1:]:
        head, _, rest = chunk.partition(b"\x02")
        message, _, names = rest.rpartition(b"\x02")
        sha = head.decode("ascii", "replace")
        if sha not in dates:
            continue  # a control character in a message
        found[sha] = Commit(sha, dates[sha], message.decode("utf-8", "replace"), tuple(
            os.fsdecode(n) for n in names.strip(b"\n\0").split(b"\0") if n))
    return found


def _user_words(store: StorePaths, keys: list[str]) -> list[UserWords] | None:
    """What the user said in the main copies of a session; None when one cannot be read now."""
    words: list[UserWords] = []
    with tempfile.TemporaryDirectory() as tmp:
        for key in keys:
            path = store.local.joinpath(*key.split("/"))
            if not path.is_file():  # pruned: the history ref has it
                data = history.read_blob(store, key)
                if data is None:
                    return None
                path = Path(tmp) / "t.jsonl"
                path.write_bytes(data)
            words += ClaudeCodeAdapter().user_words(path)
    return words


def _versions(store: StorePaths, sha: str) -> set[str]:
    """A commit and the ones it was rewritten from."""
    found: set[str] = set()
    old: str | None = sha
    while old and old not in found:
        found.add(old)
        try:
            old = read_checkpoint(store, old).rewritten_from
        except (OSError, RecordError):
            break
    return found


def _window_start(previous: list[float], at: float) -> float:
    """When the words for a commit made at `at` begin: at the session's last commit before it that was
    not made together with it; 0 without one."""
    for time in sorted(previous, reverse=True):
        if at - time > TOGETHER_SECONDS:
            return time
        at = time
    return 0


def _index_reasons(store: StorePaths, conn: sqlite3.Connection, only_session: str | None) -> int:
    """Choose the reason of every commit that has none yet or whose basis changed: the rule, the
    transcripts of its sessions or their commits. Returns how many commits it looked at.

    A session's words count for a commit when they were said after the session's previous commit and
    not after this one, by author date: an amend or a rebase keeps it. Commits made together share the
    words. An earlier version of the commit is no previous commit."""
    linked = {sha: sids.split("\n") for sha, sids in conn.execute(
        "SELECT sha, session_ids FROM commits WHERE session_ids != '' ORDER BY sha")}
    by_session: dict[str, list[str]] = {}
    for sha, sids in linked.items():
        for sid in sids:
            by_session.setdefault(sid, []).append(sha)
    indexed = {sid for sid, in conn.execute("SELECT session_id FROM sessions")}
    copies: dict[str, dict[str, str]] = {}
    for key, digest in conn.execute("SELECT path, digest FROM sources WHERE path LIKE "
                                    "'raw/sessions/%' ORDER BY path"):
        main = _RAW_MAIN.fullmatch(key)
        if main and main["sid"] in indexed:
            copies.setdefault(main["sid"], {})[key] = digest
    known = dict(conn.execute("SELECT sha, basis FROM reason_basis"))
    due = {}
    for sha, sids in linked.items():
        if only_session and only_session not in sids:
            continue
        basis = _sha256(json.dumps([RULE_VERSION, [[s, copies.get(s), by_session[s]] for s in sids]]
                                   ).encode())
        if known.get(sha) != basis:
            due[sha] = basis
    gone = [sha for sha in known if sha not in linked]
    if not due and not gone:
        return 0

    dates = _dates(store, list(linked)) if due else {}
    times = {sha: parse_time(date) for sha, date in dates.items()}
    order = sorted(times, key=lambda sha: (times[sha], sha))
    versions = {sha: _versions(store, sha) for sha in order if sha in due}
    earlier = {sha: [s for s in order[:n] if s not in versions[sha]][-EARLIER_COMMITS:]
               for n, sha in enumerate(order) if sha in due}
    needed = dict.fromkeys(s for sha, before in earlier.items() for s in (sha, *before))
    commits = _read_commits(store, dates, list(needed)) if needed else {}
    terms = {sha: commit_terms(commit) for sha, commit in commits.items()}
    said: dict[str, list[UserWords] | None] = {}
    # a commit that Git has deleted since has no reason
    chosen: dict[str, list[Quote]] = {sha: [] for sha in due if sha not in dates}
    for sha, before in earlier.items():
        for sid in linked[sha]:
            if sid not in said:
                said[sid] = _user_words(store, list(copies.get(sid, ())))
        if any(said[sid] is None for sid in linked[sha]):
            continue  # tried again by the next refresh
        words = []
        for sid in linked[sha]:
            start = _window_start([times[c] for c in by_session[sid] if c in times
                                   and c not in versions[sha] and times[c] <= times[sha]], times[sha])
            words += [(sid, w) for w in said[sid] if start < parse_time(w.timestamp) <= times[sha]]
        chosen[sha] = choose(words, commits[sha], [terms[s] for s in before])
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.executemany("DELETE FROM reasons WHERE sha=?", [(s,) for s in [*gone, *chosen]])
        conn.executemany("DELETE FROM reason_basis WHERE sha=?", [(s,) for s in gone])
        conn.executemany("INSERT INTO reasons(sha, rank, session_id, date, question, text) "
                         "VALUES(?, ?, ?, ?, ?, ?)",
                         [(sha, n, q.session_id, q.date, q.question, q.text)
                          for sha, quotes in chosen.items() for n, q in enumerate(quotes)])
        conn.executemany("INSERT OR REPLACE INTO reason_basis VALUES(?, ?)",
                         [(sha, due[sha]) for sha in chosen])
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    return len(chosen)


def _work(store: StorePaths, session_id: str | None, result: dict) -> None:
    conn = connect(store)
    try:
        sources = _Sources(conn)
        on_disk = {p.stem for p in (store.records / "sessions").glob("*.json")
                   if is_safe_name(p.stem)}
        ids = [session_id] if session_id else sorted(on_disk)
        cache: list[list[str]] = []

        def branch_paths() -> list[str]:
            if not cache:
                cache.append(_branch_paths(store))
            return cache[0]

        for sid in ids:
            try:
                if _index_one(store, conn, sources, sid, branch_paths):
                    result["sessions_indexed"] += 1
            except Exception as e:  # one bad session never blocks the rest
                log.warning("index: session %s failed: %s", sid, e)
                result["lag"] += 1
        if not session_id:
            known = {r[0] for r in conn.execute("SELECT session_id FROM sessions")}
            for sid in sorted(known - on_disk):
                conn.execute("BEGIN IMMEDIATE")
                _drop_session(conn, sid, set(sources.rows))
                conn.execute("COMMIT")
                result["sessions_removed"] += 1
        sources = _Sources(conn)
        indexed, removed, pending = _index_commits(store, conn, sources, session_id)
        result.update(commits_indexed=indexed, commits_removed=removed, pending_commits=pending)
        result["lag"] += pending
        _link(conn)
        try:
            result["reasons_chosen"] = _index_reasons(store, conn, session_id)
        except Exception as e:  # search works without them; the next refresh tries again
            log.warning("index: reasons failed: %s", e)
            result["lag"] += 1
        if result["sessions_indexed"] or result["sessions_removed"] or not conn.execute(
                "SELECT 1 FROM meta WHERE key=?", (EXCHANGE_KEYS[0],)).fetchone():
            stats = conn.execute(EXCHANGE_STATS).fetchone()
            conn.executemany("INSERT OR REPLACE INTO meta VALUES(?, ?)",
                             [(k, str(v)) for k, v in zip(EXCHANGE_KEYS, stats)])
    finally:
        conn.close()


def _run(store: StorePaths, session_id: str | None, lock_timeout: float) -> dict:
    result = {"sessions_indexed": 0, "sessions_removed": 0, "commits_indexed": 0,
              "commits_removed": 0, "pending_commits": 0, "reasons_chosen": 0, "lag": 0,
              "locked": False}
    try:
        with _lock(store, lock_timeout):
            _work(store, session_id, result)
    except LockTimeout:
        result.update(locked=True, lag=-1)
    return result


def refresh(store: StorePaths, lock_timeout: float = 60) -> dict:
    """The gap check: index what changed since the last run and drop rows of sessions whose record
    is gone. Returns counts plus `lag`, the sources still behind (-1 when another writer holds the
    lock past `lock_timeout`; the index is then as current as that writer makes it)."""
    return _run(store, None, lock_timeout)


def index_session(store: StorePaths, session_id: str, lock_timeout: float = 60) -> dict:
    """Refresh one session and the checkpoints that name it; same result shape as `refresh`."""
    if not is_safe_name(session_id):
        raise ValueError(f"unsafe session id: {session_id!r}")
    return _run(store, session_id, lock_timeout)


def purge_removed(store: StorePaths, lock_timeout: float) -> bool:
    """After records were deleted on purpose: refresh an existing index, then rewrite its file, as
    SQLite keeps the text of deleted rows in free pages and in the word index. Creates no index.
    False when another writer holds the lock past `lock_timeout`; the next refresh drops the rows."""
    if not db_path(store).is_file():
        return True
    if refresh(store, lock_timeout)["locked"]:
        return False
    try:
        with _lock(store, lock_timeout):
            conn = connect(store)
            try:
                conn.execute("INSERT INTO docs_fts(docs_fts) VALUES('optimize')")
                conn.execute("VACUUM")
            finally:
                conn.close()
    except LockTimeout:
        return False
    return True


def rebuild(store: StorePaths, lock_timeout: float = 60) -> dict:
    """Delete the index file, then refresh."""
    try:
        with _lock(store, lock_timeout):
            for suffix in ("", "-wal", "-shm"):
                Path(str(db_path(store)) + suffix).unlink(missing_ok=True)
    except LockTimeout:
        return {"locked": True, "lag": -1}
    return refresh(store, lock_timeout)
