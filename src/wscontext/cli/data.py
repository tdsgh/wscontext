"""What the read commands share: session lookup, transcript turns and `--since` values."""

import re
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from wscontext.adapters.base import Item
from wscontext.adapters.claude_code import ClaudeCodeAdapter, count_prompts
from wscontext.capture.state import active_path, read_json, turn_state_path
from wscontext.gitutil import GitError
from wscontext.history.branch import ls_blobs, read_blob, read_tip
from wscontext.store.paths import StorePaths, is_safe_name
from wscontext.store.records import RecordError, SessionRecord, read_session

_DURATION = re.compile(r"(\d+)([smhdw])")
_UNITS = {"s": "seconds", "m": "minutes", "h": "hours", "d": "days", "w": "weeks"}


@dataclass
class TurnView:
    index: int
    started_at: str | None
    prompt: str | None  # None when the transcript was not captured or its format is unknown
    tool_calls: dict[str, int]
    tokens: dict[str, int] | None
    items: list[Item] = field(default_factory=list)  # full content; empty without a transcript
    automatic: bool = False  # Claude Code wrote the prompt, not the user


def parse_time(value: str | None) -> datetime | None:
    """An ISO timestamp as an aware UTC datetime; None when absent or unparseable."""
    try:
        parsed = datetime.fromisoformat(value) if value else None
    except ValueError:
        return None
    if parsed is not None and parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def parse_since(text: str, now: datetime | None = None) -> datetime:
    """`7d`, `12h`, `30m` (ago) or an ISO date or timestamp, as an aware UTC datetime."""
    m = _DURATION.fullmatch(text.strip())
    if m:
        return (now or datetime.now(timezone.utc)) - timedelta(**{_UNITS[m.group(2)]: int(m.group(1))})
    parsed = parse_time(text.strip())
    if parsed is None:
        raise ValueError(f"not a date or duration: {text!r}")
    return parsed


def repo_path(store: StorePaths, path: str) -> str:
    """A path given relative to the working directory, as repo-relative POSIX."""
    try:
        return (Path.cwd() / path).resolve().relative_to(store.root.resolve()).as_posix()
    except ValueError:
        return path


def active_ids(store: StorePaths) -> set[str]:
    """IDs of the sessions `state/active.json` lists as open on this machine."""
    return {sid for sessions in read_json(active_path(store)).values() if isinstance(sessions, dict)
            for sid in sessions}


def session_status(record: SessionRecord, active: set[str]) -> str:
    """`imported`, `running`, `unfinished`, `finished` or `finalized-idle`.

    `unfinished`: no end recorded and not open on this machine, e.g. a session fetched mid-run.
    """
    if record.imported_at:
        return "imported"
    if record.ended_at is None:
        return "running" if record.session_id in active else "unfinished"
    return "finalized-idle" if record.ended_by == "idle" else "finished"


def list_sessions(store: StorePaths) -> list[SessionRecord]:
    """Every readable session record, newest start first."""
    found = []
    for path in sorted((store.records / "sessions").glob("*.json")):
        try:
            found.append(read_session(store, path.stem))
        except (OSError, RecordError):
            continue
    return sorted(found, key=lambda r: r.started_at or "", reverse=True)


def find_session(store: StorePaths, ref: str) -> SessionRecord | list[str] | None:
    """The record for an exact session ID or a unique prefix; the candidates when ambiguous."""
    if not is_safe_name(ref):
        return None
    records = list_sessions(store)
    for rec in records:
        if rec.session_id == ref:
            return rec
    matches = [r for r in records if r.session_id.startswith(ref)]
    if len(matches) == 1:
        return matches[0]
    return sorted(r.session_id for r in matches) or None


@contextmanager
def session_copy(store: StorePaths, sid: str, agent: str | None = None) -> Iterator[Path | None]:
    """The stored transcript of a session, or of one of its agents, as a file to read: from `raw/`,
    or when it was pruned there, from the history branch. None without a copy."""
    data = None
    if agent is not None:
        rel = f"raw/subagents/{sid}/{agent}.jsonl"
        found = [store.local / rel] if is_safe_name(agent) and (store.local / rel).is_file() else []
        if not found and is_safe_name(agent):
            data = read_blob(store, rel)
    else:
        found = sorted((store.raw / "sessions").glob(f"????-??-??-{sid}.jsonl"))
        if not found:
            tip = read_tip(store)
            name = re.compile(rf"raw/sessions/\d{{4}}-\d\d-\d\d-{re.escape(sid)}\.jsonl")
            try:
                paths = sorted(p for p in (ls_blobs(store, tip) if tip else ()) if name.fullmatch(p))
            except GitError:
                paths = []
            data = read_blob(store, paths[-1]) if paths else None
    if data is None:
        yield found[0] if found else None
        return
    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / "t.jsonl"
        copy.write_bytes(data)
        yield copy


def transcript_turns(store: StorePaths, record: SessionRecord, whole: bool = False) -> list[TurnView]:
    """The session's turns with prompts when the captured transcript is readable.

    Falls back to the record's own turns, without prompts, for a missing transcript or an
    unknown format. whole=True leaves tool inputs and results uncut.
    """
    with session_copy(store, record.session_id) as copy:
        parsed = ClaudeCodeAdapter().parse(copy, whole=whole) if copy else None
    if parsed is not None and parsed.supported and parsed.turns:
        return [TurnView(t.index, t.started_at, t.prompt, t.tool_calls, t.tokens, t.items, t.automatic)
                for t in parsed.turns]
    return [TurnView(t.index, t.started_at or None, None, t.tool_calls, t.tokens)
            for t in record.turns]


def had_prompt(store: StorePaths, record: SessionRecord) -> bool:
    """Whether a person asked anything in the session; `/clear` alone does not count. A session
    without a prompt is left out of lists, search and counts, and is still stored and shared.

    A finished record says so. A running session's turn state does, from its first prompt on. Else,
    as for a record from before 0.8.0, the stored transcript decides, or without one the record's
    own turns."""
    state = read_json(turn_state_path(store, record.session_id))
    if record.prompts or state.get("turns") or record.tool_calls or record.ctx_calls:
        return True
    if record.prompts is not None:
        return False
    if state and record.ended_at is None and not any(
            (store.raw / "sessions").glob(f"????-??-??-{record.session_id}.jsonl")):
        return False
    if record.ended_by and not record.turns and record.transcript_bytes is None:
        return False  # its final step found no transcript: spares a look at the history ref
    turns = transcript_turns(store, record)
    return bool(count_prompts(turns)) or any(t.prompt is None for t in turns)


class GraphError(Exception):
    """The graph could not be refreshed or opened."""


# how long a command waits for a refresh by another process, such as the one each commit starts
REFRESH_WAIT_SECONDS = 1


def open_graph(store: StorePaths, config):
    """Refresh the graph within `config.graph.query_budget_ms`, then open it read-only. While another
    process works on it, wait: that long for the first build, else `REFRESH_WAIT_SECONDS`.

    Returns the connection and the `Freshness` of the refresh; raises `GraphError`.
    """
    import sqlite3
    import time

    from wscontext.graph import build, db
    budget = config.graph.query_budget_ms
    began = time.monotonic()
    deadline = began + budget / 1000
    try:
        while True:
            fresh = build.refresh(store, config, budget)
            budget = max(0, round((deadline - time.monotonic()) * 1000))
            wait = fresh.busy and budget > 0
            try:
                conn = db.connect(store, readonly=True)
            except db.GraphUnavailable:
                if not wait:
                    raise
            else:
                # `last_build_at` is there once a build is complete, history and sessions included
                if not wait or time.monotonic() - began >= REFRESH_WAIT_SECONDS and conn.execute(
                        "SELECT 1 FROM meta WHERE key='last_build_at'").fetchone():
                    return conn, fresh
                conn.close()
            time.sleep(0.05)
    except (GitError, OSError, sqlite3.Error, db.GraphUnavailable) as e:
        raise GraphError(str(e)) from e


def graph_caveats(fresh) -> tuple[list[str], str]:
    """The call-log flags and the note for what may make a graph answer incomplete."""
    flags, note = [], []
    if fresh.busy:
        flags.append("graph-busy")
        note.append("graph-busy: another process is updating the graph; this answer comes from "
                    "the graph as it is.")
    elif not fresh.complete:
        flags.append("graph-incomplete")
        note.append("graph-incomplete: the graph is still being built, so this answer may be "
                    "missing results; rerun in a moment.")
    if fresh.parse_errors:
        flags.append("parse-errors")
        shown = ", ".join(fresh.parse_errors[:3]) + (", ..." if len(fresh.parse_errors) > 3 else "")
        note.append(f"parse-errors: {len(fresh.parse_errors)} file(s) could not be parsed "
                    f"completely ({shown}).")
    if fresh.unavailable:
        flags.append("language-unavailable")
        note.append("language-unavailable: no parser for " + ", ".join(fresh.unavailable)
                    + "; files in those languages are missing.")
    return flags, "\n".join(note)
