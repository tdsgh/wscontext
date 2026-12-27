"""`ctx stats [--since <date|duration>]`: one screen on whether wscontext works, what it holds and
whether it is used. Offline, and it writes nothing, not even the call log."""

from wscontext.cli.data import parse_since
from wscontext.cli.output import Reply, error
from wscontext.config import Config
from wscontext.stats import screen
from wscontext.store.paths import StorePaths

# the views of 0.7.0, now under `ctx dev stats`
VIEWS = ("data", "turns", "queries", "hooks", "session", "code")


def add_arguments(parser) -> None:
    parser.add_argument("view", nargs="*", help="none: the views of 0.7.0 are under `ctx dev stats`")
    parser.add_argument("--since", help="count lookups, briefs, hints and notices since a date or a "
                                        f"duration like 7d (default: {screen.USE_DAYS}d)")


def _moved(view: list[str], as_json: bool) -> Reply:
    given = " ".join(view)
    if view[0] in VIEWS:
        reply = error(f"`ctx stats {given}` is a developer view since 0.8.0: run `ctx dev stats {given}`.",
                      as_json)
    elif view[0] == "decisions":
        reply = error("`ctx stats decisions` was removed in 0.8.0.", as_json)
    else:
        reply = error(f"`ctx stats` takes no view: {given!r}", as_json)
    reply.code, reply.log = 2, False
    return reply


def run(args, store: StorePaths, config: Config) -> Reply:
    if args.view:
        return _moved(args.view, args.json)
    try:
        since = parse_since(args.since) if args.since else None
    except ValueError as e:
        reply = error(str(e), args.json)
        reply.log = False
        return reply
    figures = screen.collect(store, config, since)
    return Reply(screen.as_json(figures) if args.json else screen.render(figures), log=False)
