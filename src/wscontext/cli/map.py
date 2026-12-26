"""`ctx map <file>...`: the other files, tests and past sessions that a change to these files concerns."""

from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from wscontext.adapters.claude_code import is_clear, prompt_without_wrappers
from wscontext.cli.data import (GraphError, graph_caveats, had_prompt, open_graph, parse_time,
                                transcript_turns)
from wscontext.cli.output import (Block, Reply, block_budget, error, estimate_tokens, quote,
                                  render)
from wscontext.config import Config
from wscontext.graph import query, rank
from wscontext.graph.history import BULK_FILES
from wscontext.store.paths import StorePaths
from wscontext.store.records import RecordError, read_session

# per section, without --limit or --full
LIMITS = {"files": 10, "tests": 5, "sessions": 5}
# under this many usable commits, "changed together" proves little and the answer says so
FEW_COMMITS = 20
# without --full: listed files and called names in one reason, and characters of a first prompt
LISTED_SHOWN = 2
NAMES_SHOWN = 3
PROMPT_CHARS = 200
EPOCH = datetime.min.replace(tzinfo=timezone.utc)


def add_arguments(parser) -> None:
    parser.add_argument("paths", nargs="+", metavar="FILE", help="files that are expected to change")


def _suggestion_block(kind: str, found: rank.Suggestion, full: bool) -> Block:
    """One suggested file and why: the commits it shares with listed files, then its imports."""
    together = found.together if full else found.together[:LISTED_SHOWN]
    reasons = []
    if together:
        shown = [f"with `{t.path}` in {t.count} of its {t.commits} commits" for t in together]
        more = len(found.together) - len(together)
        if more:
            shown.append(f"with {more} more listed file{'s' * (more != 1)}")
        reasons.append("changed together " + ", ".join(shown))
    imports = found.imports if full else found.imports[:LISTED_SHOWN]
    edges = []
    for dependent in imports:
        names = list(dict.fromkeys(use.name for use in dependent.uses))
        reason = f"imports `{dependent.target}`"
        if names:
            shown = names if full else names[:NAMES_SHOWN]
            reason += " and calls " + ", ".join(f"`{n}()`" for n in shown)
            if len(names) > len(shown):
                reason += f" and {len(names) - len(shown)} more"
        reasons.append(reason)
        edges.append({"path": dependent.target, "calls": names})
    more = len(found.imports) - len(imports)
    if more:
        reasons.append(f"imports {more} more listed file{'s' * (more != 1)}")
    return Block(kind, found.path, "; ".join(reasons),
                 extra={"path": found.path,
                        "together": [{"path": t.path, "count": t.count, "commits": t.commits}
                                     for t in together],
                        "imports": edges})


def _session_block(store: StorePaths, record, full: bool) -> Block:
    # the first prompt with text a person typed: without it, a wrapper such as the IDE's note on
    # the open file would fill the line
    first = next((t.prompt for t in transcript_turns(store, record)
                  if t.prompt is not None and not is_clear(t.prompt)
                  and prompt_without_wrappers(t.prompt)), None)
    if first is None:
        body = ["first prompt unavailable: transcript not captured or format not recognised"]
    else:
        if not full:
            first = prompt_without_wrappers(first)
            if len(first) > PROMPT_CHARS:
                first = first[:PROMPT_CHARS].rstrip() + " ..."
        body = quote(first).split("\n")
    return Block("session", record.session_id, "first prompt:", (record.started_at or "")[:10] or None,
                 body, [f"ctx show {record.session_id}"], {"first_prompt": first})


def _sessions(store: StorePaths, conn, paths: list[str]) -> list:
    """The records of the sessions whose commits changed a listed file, newest first. A session
    without a prompt is left out."""
    committed: dict[str, str] = {}
    for path in paths:
        for link in query.sessions_for(conn, path):
            committed.setdefault(link.session_id, link.committed_at)
    found = []
    for session_id, date in committed.items():
        try:
            record = read_session(store, session_id)
        except (OSError, RecordError):
            continue
        if had_prompt(store, record):
            found.append((parse_time(record.started_at) or parse_time(date) or EPOCH, session_id, record))
    return [record for _, _, record in sorted(found, key=lambda f: f[:2], reverse=True)]


def run(args, store: StorePaths, config: Config) -> Reply:
    root = store.root.resolve()
    listed: dict[str, bool] = {}  # repository path -> the file exists
    for given in args.paths:
        absolute = (Path.cwd() / given).resolve()
        try:
            rel = absolute.relative_to(root).as_posix()
        except ValueError:
            return error(f"{given} is outside the repository", args.json)
        if absolute.is_dir():
            return error(f"{given} is a folder; `ctx map` takes files", args.json)
        listed[rel] = absolute.is_file()
    try:
        conn, fresh = open_graph(store, config)
    except GraphError as e:
        return error(f"no code graph available ({e}); run `ctx rebuild --graph`", args.json)
    flags, caveats = graph_caveats(fresh)
    command = "ctx map " + " ".join(args.paths)
    existing = [path for path, exists in listed.items() if exists]
    with closing(conn):
        outlines = {path: query.file_outline(conn, path) for path in existing}
        suggested = rank.suggest(conn, store.root, existing)
        row = conn.execute("SELECT value FROM meta WHERE key = 'cochange_used'").fetchone()
        records = _sessions(store, conn, existing)

    new = [path for path, exists in listed.items() if not exists]
    unread = [path for path, o in outlines.items() if o is None or o.status == "skipped"]
    # no count yet means none were usable, unless the graph has not got that far
    usable = int(row[0]) if row else 0 if fresh.complete else None
    notes = [f"`{path}` is new (no such file): no suggestions come from it." for path in new]
    if unread:
        notes.append("No dependency information for " + ", ".join(f"`{p}`" for p in unread)
                     + ": the graph does not read " + ("this file." if len(unread) == 1 else
                                                       "these files."))
    if usable is not None and usable < FEW_COMMITS:
        notes.append(f"Little history: {usable} commit{'s' * (usable != 1)} could be used for "
                     f"\"changed together\" (merges and commits of over {BULK_FILES} files are "
                     "not used).")
    note = "\n".join(x for x in (*notes, caveats) if x)

    found = {"files": suggested.files, "tests": suggested.tests, "sessions": records}
    limits = {name: args.limit or (None if args.full else most) for name, most in LIMITS.items()}
    sections = {name: [_session_block(store, item, args.full) if name == "sessions" else
                       _suggestion_block(name.removesuffix("s"), item, args.full)
                       for item in items[:limits[name]]]
                for name, items in found.items()}
    if not args.full:
        # over the token budget the longest section gives up a result, so none disappears
        room = block_budget(command) - estimate_tokens(note)
        while sum(estimate_tokens(b.text()) + 1 for s in sections.values() for b in s) > room:
            longest = max(sections.values(), key=len)
            if len(longest) <= 1:
                break
            longest.pop()
    left = {name: len(found[name]) - len(blocks) for name, blocks in sections.items()}
    counts = ", ".join(f"{n} {name if n != 1 else name.removesuffix('s')}"
                       for name, n in left.items() if n)
    blocks = [b for section in sections.values() for b in section]
    return Reply(render(command, blocks, full=args.full, as_json=args.json,
                        omitted=sum(left.values()),
                        hint=f"Left out: {counts}. Rerun with --limit N or --full.", note=note,
                        meta={"paths": [{"path": path, "new": not exists,
                                         "dependencies": None if not exists else path not in unread}
                                        for path, exists in listed.items()],
                              "usable_commits": usable, "left_out": left, "flags": flags}),
                 results=len(blocks), flags=flags)
