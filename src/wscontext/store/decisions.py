"""Decision records: one file per distillation run and per change, never edited.

Machine-written records live under `records/decisions/<source>/<run>.json`; changes
(supersede, restore, reject) under `records/decision-events/<event>.json`. A reviewed
record is a Markdown file in the repository, `.wscontext/decisions/<id>.md`.
"""

import hashlib
import json
import re
import secrets
import time
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import ClassVar

from wscontext.config import Config
from wscontext.redact.redactor import redact_value
from wscontext.store.paths import StorePaths, is_safe_name
from wscontext.store.records import RecordError, atomic_write, read_record, write_record


@dataclass(kw_only=True)
class Decision:
    id: str  # "<run>-<n>"
    text: str
    why: str = ""
    rejected: list[str] = field(default_factory=list)
    files: list[str] = field(default_factory=list)
    names: list[str] = field(default_factory=list)
    source_kind: str = "session"  # "session" or "document"
    source: str = ""  # a session ID, or `source_key(path, heading)`
    exchange: int | None = None
    source_date: str = ""
    author: str = ""


@dataclass(kw_only=True)
class DecisionRun:
    CURRENT_SCHEMA: ClassVar[int] = 1
    run: str
    source: str
    source_kind: str
    model: str = ""
    input_hash: str = ""
    usage: dict = field(default_factory=dict)
    cost_usd: float | None = None
    created_at: str = ""
    decisions: list[Decision] = field(default_factory=list)
    schema_version: int = CURRENT_SCHEMA


@dataclass(kw_only=True)
class DecisionEvent:
    CURRENT_SCHEMA: ClassVar[int] = 1
    event: str
    kind: str  # "supersede", "restore" or "reject"
    record: str  # the record changed: the old one for supersede and restore
    by: str | None = None  # supersede: the record that replaced it
    origin: str = "machine-written"  # "machine-written", or "reviewed" for a change made by a person
    at: str = ""
    author: str = ""
    schema_version: int = CURRENT_SCHEMA


@dataclass(frozen=True)
class CurrentDecision:
    decision: Decision
    status: str  # "active" or "superseded"
    superseded_by: str | None
    origin: str  # "machine-written" or "reviewed"
    superseded_origin: str | None = None  # origin of the change that replaced it


def _new_id() -> str:
    return time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()) + "-" + secrets.token_hex(3)


def new_run_id() -> str:
    return _new_id()


def new_event_id() -> str:
    return _new_id()


def source_key(path: str, heading: str) -> str:
    return "doc-" + hashlib.sha256(f"{path}\0{heading}".encode()).hexdigest()[:16]


def _checked(*names: str) -> None:
    for name in names:
        if not is_safe_name(name):
            raise RecordError(f"unsafe record name: {name!r}")


def run_path(store: StorePaths, source: str, run: str) -> Path:
    _checked(source, run)
    return store.records / "decisions" / source / f"{run}.json"


def event_path(store: StorePaths, event: str) -> Path:
    _checked(event)
    return store.records / "decision-events" / f"{event}.json"


def _no_overwrite(path: Path) -> None:
    if path.exists():
        raise FileExistsError(path)


def write_run(store: StorePaths, rec: DecisionRun, config: Config) -> Path:
    path = run_path(store, rec.source, rec.run)
    _no_overwrite(path)
    return write_record(path, rec, config)


def write_event(store: StorePaths, rec: DecisionEvent, config: Config) -> Path:
    path = event_path(store, rec.event)
    _no_overwrite(path)
    return write_record(path, rec, config)


def read_run(path: Path) -> DecisionRun:
    run = read_record(path, DecisionRun)
    known = {f.name for f in fields(Decision)}
    try:
        run.decisions = [Decision(**{k: v for k, v in d.items() if k in known}) for d in run.decisions]
    except (TypeError, AttributeError) as e:
        raise RecordError(f"DecisionRun: {e}") from None
    return run


def read_event(path: Path) -> DecisionEvent:
    return read_record(path, DecisionEvent)


# reviewed records

_REVIEWED_DIR = "decisions"


def reviewed_path(store: StorePaths, decision_id: str) -> Path:
    _checked(decision_id)
    return store.committed / _REVIEWED_DIR / f"{decision_id}.md"


def write_reviewed(store: StorePaths, decision: Decision, config: Config) -> Path:
    """Write the reviewed file for `decision`. The text passes the redactor, like any store write."""
    d = redact_value({"text": decision.text, "why": decision.why, "rejected": decision.rejected,
                      "files": decision.files, "names": decision.names}, config)
    out = ["---", f"id: {decision.id}", f"source: {decision.source}",
           f"files: {json.dumps(d['files'], ensure_ascii=False)}",
           f"names: {json.dumps(d['names'], ensure_ascii=False)}", "---", "", d["text"]]
    if d["why"]:
        out += ["", "## Why", "", d["why"]]
    if d["rejected"]:
        out += ["", "## Rejected", ""] + [f"- {r}" for r in d["rejected"]]
    path = reviewed_path(store, decision.id)
    atomic_write(path, ("\n".join(out) + "\n").encode("utf-8"))
    return path


def read_reviewed(path: Path) -> Decision:
    """The decision a reviewed file holds. What the file does not carry (exchange, date, author) is empty."""
    text = path.read_bytes().decode("utf-8").replace("\r\n", "\n")
    m = re.match(r"---\n(.*?)\n---\n(.*)\Z", text, re.S)
    if m is None:
        raise RecordError(f"{path}: no front matter")
    meta: dict[str, str] = {}
    for line in m.group(1).split("\n"):
        key, sep, value = line.partition(":")
        if sep:
            meta[key.strip()] = value.strip()
    try:
        files, names = json.loads(meta.get("files", "[]")), json.loads(meta.get("names", "[]"))
    except json.JSONDecodeError as e:
        raise RecordError(f"{path}: {e}") from None
    if not meta.get("id") or not isinstance(files, list) or not isinstance(names, list):
        raise RecordError(f"{path}: bad front matter")
    body = m.group(2).strip()
    rejected: list[str] = []
    why = ""
    if "\n## Rejected\n" in "\n" + body + "\n":
        body, _, tail = ("\n" + body + "\n").partition("\n## Rejected\n")
        rejected = [ln[2:].strip() for ln in tail.strip().split("\n") if ln.startswith("- ")]
        body = body.strip()
    if "\n## Why\n" in "\n" + body + "\n":
        body, _, why = ("\n" + body + "\n").partition("\n## Why\n")
        body, why = body.strip(), why.strip()
    source = meta.get("source", "")
    return Decision(id=meta["id"], text=body, why=why, rejected=rejected, files=files, names=names,
                    source_kind="document" if source.startswith("doc-") else "session", source=source)


def _scan(directory: Path, reader) -> list:
    out = []
    for path in sorted(directory.glob("**/*.json")):
        try:
            out.append(reader(path))
        except (RecordError, OSError):
            continue  # a damaged or half-synced file hides one record, not the list
    return out


def current(store: StorePaths) -> list[CurrentDecision]:
    """The decisions in force: newest run per source, plus reviewed records of any run, with events applied."""
    newest: dict[str, DecisionRun] = {}
    runs = _scan(store.records / "decisions", read_run)
    for run in runs:
        if run.source not in newest or run.run > newest[run.source].run:
            newest[run.source] = run

    reviewed: dict[str, Decision] = {}
    rdir = store.committed / _REVIEWED_DIR
    for path in sorted(rdir.glob("*.md")) if rdir.is_dir() else []:
        try:
            d = read_reviewed(path)
        except (RecordError, OSError, UnicodeDecodeError):
            continue
        reviewed[d.id] = d

    by_id: dict[str, Decision] = {}
    for run in runs:
        for d in run.decisions:
            if d.id in reviewed or newest[run.source] is run:
                by_id[d.id] = d
    for rid, r in reviewed.items():
        base = by_id.get(rid)
        by_id[rid] = r if base is None else Decision(
            **{**base.__dict__, "text": r.text, "why": r.why, "rejected": r.rejected,
               "files": r.files, "names": r.names})

    superseded: dict[str, tuple[str | None, str]] = {}
    rejected: set[str] = set()
    events = sorted(_scan(store.records / "decision-events", read_event), key=lambda e: (e.at, e.event))
    for e in events:
        if e.kind == "supersede":
            superseded[e.record] = (e.by, e.origin)
        elif e.kind == "restore":
            superseded.pop(e.record, None)
        elif e.kind == "reject":
            rejected.add(e.record)

    out = []
    for rid, d in by_id.items():
        if rid in rejected and rid not in reviewed:
            continue
        by, by_origin = superseded.get(rid, (None, None))
        out.append(CurrentDecision(
            decision=d, status="superseded" if rid in superseded else "active", superseded_by=by,
            origin="reviewed" if rid in reviewed else "machine-written", superseded_origin=by_origin))
    out.sort(key=lambda c: (c.decision.source_date, c.decision.id), reverse=True)
    return out
