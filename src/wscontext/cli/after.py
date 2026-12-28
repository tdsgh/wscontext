"""`ctx after [<commit> | <range>]`: the documents to check after a change.

`ctx after --from <commit>` is not in the help: it takes everything since the commit, the changes
that are not committed too, and adds a hash of each listed document."""

import argparse
import hashlib
import json

from wscontext.cli.output import (FOOTER, HEADER, Block, Reply, block_budget, defang, error,
                                  estimate_tokens)
from wscontext.config import Config
from wscontext.graph import documents
from wscontext.history import trace
from wscontext.store.paths import StorePaths
from wscontext.store.records import RecordError, read_checkpoint

# per group, without --limit or --full
LIMIT = 10
# without --full: changed files listed for one document
FILES_SHOWN = 4
# group -> its heading, and the line when it has nothing
GROUPS = {
    "gone": ("Documents that name something that is gone:",
             "No document names something that this change removed."),
    "changed": ("Documents that name a changed file:",
                "No document to check names a changed file."),
}


def add_arguments(parser) -> None:
    parser.add_argument("target", nargs="?", metavar="COMMIT|RANGE",
                        help="a commit or a range such as v1.0..HEAD; without it, the commits that "
                             "are not pushed and the changes that are not committed")
    parser.add_argument("--from", dest="start", help=argparse.SUPPRESS)


def _count(n: int, word: str) -> str:
    return f"{n} {word}{'s' * (n != 1)}"


def _sessions(store: StorePaths, shas: list[str]) -> set[str]:
    """The sessions linked to the commits, by trailer or checkpoint."""
    found = {sid for info in trace.commits(store, shas).values() for sid in info.sessions}
    for sha in shas:
        try:
            found.update(read_checkpoint(store, sha).session_ids)
        except (OSError, RecordError):
            continue
    return found


def _changed_block(document: str, files: list[str], full: bool) -> Block:
    shown = files if full else files[:FILES_SHOWN]
    title = ", ".join(f"`{f}`" for f in shown)
    if len(files) > len(shown):
        title += f" and {len(files) - len(shown)} more"
    return Block("changed", document, title, extra={"document": document, "files": shown,
                                                    "files_omitted": len(files) - len(shown)})


def _hashes_line(blocks: list[Block], hashes: dict[str, str]) -> str:
    """JSON, so a path with a space or a comma stays one path for the reader of a stored session."""
    listed = {b.extra["document"]: hashes[b.extra["document"]] for b in blocks}
    return defang("Content of the listed documents: " + json.dumps(listed, ensure_ascii=False))


def run(args, store: StorePaths, config: Config) -> Reply:
    if args.start is not None and args.target:
        return error("give `--from <commit>` or a commit or a range, not both", args.json)
    try:
        change = trace.change(store, args.target, args.start)
    except ValueError as e:
        return error(str(e), args.json)
    gone = documents.gone(store.root, change.before, change.after)
    named = documents.naming(store.root, change.files, trace.markdown_files(store))
    past = sorted({*gone.past, *(d for d in named if documents.is_past(d))})
    found = {
        "gone": [Block("gone", f"{f.document}:{f.line}", f"`{f.name}`",
                       extra={"document": f.document, "line": f.line, "name": f.name})
                 for f in gone.found],
        "changed": [_changed_block(document, files, args.full)
                    for document, files in named.items() if not documents.is_past(document)],
    }
    most = args.limit or (None if args.full else LIMIT)
    groups = {name: blocks[:most] for name, blocks in found.items()}
    command = "ctx after" + (f" {args.target}" if args.target else "")
    hashes = {}
    if args.start is not None:
        command += f" --from {args.start}"
        for document in {b.extra["document"] for group in groups.values() for b in group}:
            hashes[document] = hashlib.sha256((store.root / document).read_bytes()).hexdigest()[:8]
    if not args.full:
        # over the token budget the longer group gives up a result, so neither disappears
        room = block_budget(command)
        while (sum(estimate_tokens(b.text()) + 1 for g in groups.values() for b in g)
               + (estimate_tokens(_hashes_line([b for g in groups.values() for b in g], hashes))
                  if hashes else 0)) > room:
            longest = max(groups.values(), key=len)
            if len(longest) <= 1:
                break
            longest.pop()
    left = {name: len(found[name]) - len(blocks) for name, blocks in groups.items()}
    sessions = len(_sessions(store, change.commits))
    looked = (f"Looked at: {_count(len(change.commits), 'commit')}, "
              f"{_count(len(change.files), 'file')} and {_count(sessions, 'session')}"
              + ("" if args.target else ", with the changes that are not committed") + ".")
    past_line = (f"Left out: {_count(len(past), 'document')} that "
                 f"record{'s' * (len(past) == 1)} the past.") if past else None
    hint = "Rerun with --limit N or --full."
    blocks = [b for group in groups.values() for b in group]
    if args.json:
        text = json.dumps(
            {"command": command,
             "looked_at": {"commits": len(change.commits), "files": len(change.files),
                           "sessions": sessions, "before": change.before, "after": change.after},
             "results": [b.as_dict() for b in blocks], "omitted": sum(left.values()),
             "left_out": left, "past_documents": len(past),
             **({} if args.start is None else
                {"content": {b.extra["document"]: hashes[b.extra["document"]] for b in blocks}}),
             "more": hint if any(left.values()) else None}, indent=2, ensure_ascii=False)
    else:
        lines = [HEADER.format(command=command), "", looked]
        for name, (heading, nothing) in GROUPS.items():
            if not groups[name]:
                lines += ["", nothing]
                continue
            lines += ["", heading, *(b.text() for b in groups[name])]
            if left[name]:
                lines.append(f"... {left[name]} more not shown. {hint}")
        if past_line:
            lines += ["", past_line]
        if hashes:
            lines += ["", _hashes_line(blocks, hashes)]
        text = "\n".join([*lines, "", FOOTER])
    return Reply(text, results=len(blocks))
