"""What is waiting to be distilled: finished sessions and document sections (build plan D9).

The automatic set is the `backlog_sessions` most recent finished sessions, by end time, plus
every section of the documents in `[documents] paths`. A session is distilled once it has a
run under `records/decisions/<session-id>/`, made here or fetched from another clone. A
section is pending when its text hash differs from the hash of its newest run.
"""

from dataclasses import dataclass
from pathlib import Path

from wscontext.capture.state import active_path, parse_time, read_json
from wscontext.config import Config
from wscontext.distill.prompt import Input, raw_copy, section_input, session_input
from wscontext.gitutil import GitError, git
from wscontext.history.branch import ls_blobs, read_tip
from wscontext.index.build import DOCUMENT_MAX_BYTES
from wscontext.index.docs import sections
from wscontext.logs import now_iso
from wscontext.store.decisions import read_run, source_key
from wscontext.store.paths import StorePaths, is_safe_name
from wscontext.store.records import RecordError, SessionRecord, read_session

@dataclass(frozen=True)
class Source:
    kind: str  # "session" or "document"
    id: str  # the session ID, or `source_key(path, heading)` for a section
    date: str  # session end, or the document's last commit
    chars: int  # input characters after the cut
    automatic: bool  # within the set distilled without `ctx distill`
    title: str = ""  # first prompt, or the section heading
    path: str = ""  # the document, for a section


@dataclass(frozen=True)
class Section:
    key: str
    path: str
    heading: str
    line: int
    text: str


def file_sections(store: StorePaths, path: str) -> list[Section]:
    """The sections of one document, keyed. A repeated heading in one file is keyed with its
    occurrence, `Heading (2)`, so two sections never share a key."""
    file = (store.root / path).resolve()
    try:
        if not file.is_relative_to(store.root.resolve()) or not file.is_file() \
                or file.stat().st_size > DOCUMENT_MAX_BYTES:
            return []
        text = file.read_bytes().decode("utf-8", errors="replace")
    except OSError:
        return []
    seen: dict[str, int] = {}
    out = []
    for sec in sections(text, path):
        seen[sec.heading] = seen.get(sec.heading, 0) + 1
        keyed = sec.heading if seen[sec.heading] == 1 else f"{sec.heading} ({seen[sec.heading]})"
        out.append(Section(source_key(path, keyed), path, sec.heading, sec.line, sec.text))
    return out


def document_origin(store: StorePaths, path: str) -> tuple[str, str]:
    """(date, author email) of the document's last commit; now and no author when uncommitted."""
    try:
        out = git("log", "-1", "--format=%aI%x00%ae", "--", path, cwd=store.root).strip()
    except (GitError, OSError):
        out = ""
    date, _, author = out.partition("\0")
    return (date or now_iso()), author


def newest_run(store: StorePaths, source: str) -> Path | None:
    if not is_safe_name(source):
        return None
    runs = sorted((store.records / "decisions" / source).glob("*.json"))
    return runs[-1] if runs else None


def finished_sessions(store: StorePaths) -> list[SessionRecord]:
    """Sessions with an end time and not open on this machine, most recently ended first."""
    open_ids = {sid for sessions in read_json(active_path(store)).values()
                if isinstance(sessions, dict) for sid in sessions}
    out = []
    for path in (store.records / "sessions").glob("*.json"):
        sid = path.stem
        if sid in open_ids or not is_safe_name(sid):
            continue
        try:
            record = read_session(store, sid)
        except (OSError, RecordError):
            continue
        if record.ended_at:
            out.append(record)
    out.sort(key=lambda r: (parse_time(r.ended_at), r.session_id), reverse=True)
    return out


class _BranchPaths:
    """The history ref's paths, listed once and only when a local copy is missing."""

    def __init__(self, store: StorePaths):
        self.store, self.paths = store, None

    def __call__(self) -> list[str]:
        if self.paths is None:
            tip = read_tip(self.store)
            self.paths = list(ls_blobs(self.store, tip)) if tip else []
        return self.paths


def session_source(store: StorePaths, config: Config, record: SessionRecord, automatic: bool,
                   branch_paths=None) -> tuple[Source, Input] | None:
    """A session as a source, with its input; None when no stored copy exists."""
    data = raw_copy(store, record.session_id, branch_paths or _BranchPaths(store))
    if data is None:
        return None
    inp = session_input(store, config, record.session_id, record.files_touched, data)
    return Source("session", record.session_id, record.ended_at or "", len(inp.text), automatic,
                  inp.title), inp


def section_source(config: Config, sec: Section, date: str) -> tuple[Source, Input]:
    inp = section_input(config, sec.path, sec.heading, sec.text)
    return Source("document", sec.key, date, len(inp.text), True, sec.heading, sec.path), inp


def _section_current(store: StorePaths, sec: Section, inp: Input) -> bool:
    path = newest_run(store, sec.key)
    if path is None:
        return False
    try:
        return read_run(path).input_hash == inp.hash
    except (OSError, RecordError):
        return False


def pending(store: StorePaths, config: Config, automatic_only: bool = False) -> list[Source]:
    """Every source not distilled yet, newest first. `automatic_only` leaves out, and never
    reads, the sessions older than the backlog limit."""
    out: list[Source] = []
    records = finished_sessions(store)
    branch_paths = _BranchPaths(store)
    for n, record in enumerate(records):
        automatic = n < config.distill.backlog_sessions
        if automatic_only and not automatic:
            break
        if newest_run(store, record.session_id) is not None:
            continue
        found = session_source(store, config, record, automatic, branch_paths)
        if found:
            out.append(found[0])
    for path in dict.fromkeys(config.documents.paths):
        date = None
        for sec in file_sections(store, path):
            date = date or document_origin(store, path)[0]
            source, inp = section_source(config, sec, date)
            if not _section_current(store, sec, inp):
                out.append(source)
    out.sort(key=lambda s: (parse_time(s.date), s.id), reverse=True)
    return out


def find(store: StorePaths, config: Config, source_id: str) -> Source:
    """A source asked for by ID, distilled or not. Raises LookupError when it is unknown, or
    a session that is still open."""
    if is_safe_name(source_id) and (store.records / "sessions" / f"{source_id}.json").is_file():
        records = finished_sessions(store)
        for n, record in enumerate(records):
            if record.session_id == source_id:
                found = session_source(store, config, record, n < config.distill.backlog_sessions)
                if found is None:
                    raise LookupError(f"no stored copy of session {source_id}")
                return found[0]
        raise LookupError(f"session {source_id} is still open")
    for path in dict.fromkeys(config.documents.paths):
        for sec in file_sections(store, path):
            if sec.key == source_id:
                return section_source(config, sec, document_origin(store, path)[0])[0]
    raise LookupError(f"unknown source {source_id}")
