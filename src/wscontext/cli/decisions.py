"""`ctx decisions`: list decision records, and review them.

`accept` writes the reviewed file under `.wscontext/decisions/`; `reject`, `supersede` and
`restore` each write one event and commit it to the history ref. The distiller never edits a
reviewed file (→ docs/hist/wscontext-phase-4.md § 6).
"""

import json
from datetime import datetime, timedelta, timezone

from wscontext.capture.state import git_author
from wscontext.cli import freshness
from wscontext.cli.output import Block, Reply, error, quote, render
from wscontext.config import Config
from wscontext.distill import sources
from wscontext.gitutil import GitError
from wscontext.history.branch import commit_paths
from wscontext.logs import now_iso
from wscontext.store import decisions as store_decisions
from wscontext.store.decisions import CurrentDecision, DecisionEvent
from wscontext.store.paths import StorePaths
from wscontext.store.records import RecordError

ACTIONS = ["accept", "reject", "supersede", "restore"]
ORIGINS = {"machine": "machine-written", "reviewed": "reviewed"}
OFF_MESSAGE = ("ctx decisions: decision records are switched off for this repository "
               "([retrieval] enabled = false in .wscontext/config.toml).")


def add_arguments(parser) -> None:
    parser.add_argument("action", nargs="?", choices=ACTIONS,
                        help="review a record; without it, list records")
    parser.add_argument("id", nargs="?", help="the record's full ID")
    parser.add_argument("--by", metavar="NEW", help="supersede: the record that replaces OLD")
    parser.add_argument("--status", choices=["active", "superseded"])
    parser.add_argument("--origin", choices=list(ORIGINS))
    parser.add_argument("--file", metavar="PATH", help="records that concern this file")
    parser.add_argument("--session", metavar="ID", help="records from this session (or a prefix)")
    parser.add_argument("--unreviewed", action="store_true", help="machine-written records only")


def source_links(store: StorePaths, config: Config, c: CurrentDecision) -> list[str]:
    """Where the record came from: the session, or the document section."""
    d = c.decision
    if d.source_kind == "session":
        return [f"ctx show {d.source}"]
    try:
        return [f"{sources.find(store, config, d.source).path} (document section)"]
    except LookupError:
        return []


def block(c: CurrentDecision, links: list[str], *, whole: bool, by: list[str] = (),
          flags: list[str] | None = None) -> Block:
    """One record as a result block. `whole` adds why, the rejected alternatives and the names.
    `flags` are its freshness flags (→ cli/freshness.py); None when they were not worked out."""
    d = c.decision
    if c.status == "superseded":
        status = ("superseded by " + f"{c.superseded_by} ({c.superseded_origin})"
                  if c.superseded_by else "superseded in its source")
    else:
        status = "active"
    body = [*quote(d.text).split("\n"), f"status: {status}", f"origin: {c.origin}"]
    if by:
        body.append("replaces: " + ", ".join(by))
    if d.files:
        body.append("files: " + ", ".join(d.files))
    if flags:
        body.append("flags: " + ", ".join(flags))
    if whole:
        if d.names:
            body.append("names: " + ", ".join(d.names))
        if d.why:
            body += ["why:", *quote(d.why).split("\n")]
        if d.rejected:
            body += ["rejected:", *(f"  - {r}" for r in d.rejected)]
        if d.exchange is not None:
            body.append(f"exchange: {d.exchange}")
        if d.author:
            body.append(f"author: {d.author}")
    title = " ".join(d.text.split())
    return Block("decision", d.id, title if len(title) <= 80 else title[:77] + "...",
                 (d.source_date or "")[:10] or None, body, links,
                 extra={**({} if flags is None else {"flags": flags}),
                        "text": d.text, "why": d.why, "rejected": d.rejected, "files": d.files,
                        "names": d.names, "status": c.status, "origin": c.origin,
                        "superseded_by": c.superseded_by, "superseded_origin": c.superseded_origin,
                        "replaces": list(by), "source_kind": d.source_kind, "source": d.source,
                        "exchange": d.exchange, "author": d.author})


def show(args, store: StorePaths, config: Config, ref: str) -> Reply | None:
    """`ctx show` of a decision ID: the record whole. None when `ref` is not a current record."""
    found = {c.decision.id: c for c in store_decisions.current(store)}
    c = found.get(ref)
    if c is None:
        return None
    links = source_links(store, config, c)
    if c.origin == "reviewed":
        links.append(store_decisions.reviewed_path(store, ref).relative_to(store.root).as_posix())
    replaced = [o.decision.id for o in found.values() if o.superseded_by == ref]
    if c.superseded_by in found:
        links.append(f"ctx show {c.superseded_by}")
    links += [f"ctx show {r}" for r in replaced]
    stale = freshness.flags(store, [c])[ref]
    return Reply(render(f"ctx show {ref}", [block(c, links, whole=True, by=replaced, flags=stale)],
                        full=True, as_json=args.json), results=1)


def _listing(args, store: StorePaths, config: Config) -> Reply:
    if not config.retrieval.enabled:
        return Reply(json.dumps({"command": "ctx decisions", "enabled": False,
                                 "message": OFF_MESSAGE}, indent=2) if args.json else OFF_MESSAGE,
                     results=0)
    found = store_decisions.current(store)
    replaces: dict[str, list[str]] = {}
    for c in found:
        if c.superseded_by:
            replaces.setdefault(c.superseded_by, []).append(c.decision.id)
    origin = "machine-written" if args.unreviewed else ORIGINS.get(args.origin)
    path = args.file.replace("\\", "/").removeprefix("./") if args.file else None
    kept = [c for c in found
            if (not args.status or c.status == args.status)
            and (not origin or c.origin == origin)
            and (not path or path in c.decision.files)
            and (not args.session or c.decision.source.startswith(args.session))]
    shown = kept[:args.limit] if args.limit else kept
    blocks = [block(c, source_links(store, config, c), whole=False,
                    by=replaces.get(c.decision.id, [])) for c in shown]
    return Reply(render("ctx decisions", blocks, full=args.full, as_json=args.json,
                        omitted=len(kept) - len(shown),
                        hint="Use --limit N, a filter or --full to see more.",
                        meta={"total": len(kept)}), results=len(kept))


def _event_time(store: StorePaths) -> str:
    """Now, or one second after the newest event, so events written in one second keep their order."""
    newest = ""
    for path in (store.records / "decision-events").glob("*.json"):
        try:
            newest = max(newest, store_decisions.read_event(path).at)
        except (RecordError, OSError):
            continue
    now = now_iso()
    if newest and now <= newest:
        try:
            return (datetime.fromisoformat(newest) + timedelta(seconds=1)).astimezone(
                timezone.utc).isoformat(timespec="seconds")
        except ValueError:
            pass
    return now


def _event(store: StorePaths, config: Config, kind: str, record: str, by: str | None = None) -> None:
    """Write one event made by a person, and commit it to the history ref."""
    path = store_decisions.write_event(store, DecisionEvent(
        event=store_decisions.new_event_id(), kind=kind, record=record, by=by, origin="reviewed",
        at=_event_time(store), author=git_author(store)), config)
    try:
        commit_paths(store, [path], f"wscontext: decision {kind} {record}")
    except (GitError, OSError, ValueError):
        pass  # the event is stored; the next history commit carries it


def _act(args, store: StorePaths, config: Config) -> Reply:
    found = {c.decision.id: c for c in store_decisions.current(store)}
    if not args.id:
        return error(f"ctx decisions {args.action} needs a record ID", args.json)
    c = found.get(args.id)
    if c is None:
        return error(f"no decision record {args.id!r}", args.json)
    reviewed = store_decisions.reviewed_path(store, args.id).relative_to(store.root).as_posix()
    if args.action == "accept":
        if c.origin == "reviewed":
            return error(f"{args.id} is already reviewed: {reviewed}", args.json)
        written = store_decisions.write_reviewed(store, c.decision, config)
        text = (f"Accepted {args.id}. Wrote {written.relative_to(store.root).as_posix()}: edit it "
                "if the text needs it, and commit it with the code.")
        result = {"accepted": args.id, "file": reviewed}
    elif args.action == "reject":
        if c.origin == "reviewed":
            return error(f"{args.id} is reviewed; delete its file {reviewed} to remove it",
                         args.json, file=reviewed)
        _event(store, config, "reject", args.id)
        text = f"Rejected {args.id}. It is removed and will not be made again from the same source."
        result = {"rejected": args.id}
    elif args.action == "supersede":
        if not args.by:
            return error("supersede needs --by NEW", args.json)
        if args.by == args.id:
            return error("a record cannot supersede itself", args.json)
        if args.by not in found:
            return error(f"no decision record {args.by!r}", args.json)
        _event(store, config, "supersede", args.id, args.by)
        text = f"Marked {args.id} superseded by {args.by}."
        result = {"superseded": args.id, "by": args.by}
    else:
        if c.status != "superseded":
            return error(f"{args.id} is not superseded", args.json)
        _event(store, config, "restore", args.id)
        text = f"{args.id} is active again."
        result = {"restored": args.id}
    return Reply(json.dumps({"command": f"ctx decisions {args.action}", **result}, indent=2)
                 if args.json else text, report=True)


def run(args, store: StorePaths, config: Config) -> Reply:
    if args.action:
        return _act(args, store, config)
    if args.id or args.by:
        return error("an ID or --by needs a command: " + ", ".join(ACTIONS), args.json)
    return _listing(args, store, config)
