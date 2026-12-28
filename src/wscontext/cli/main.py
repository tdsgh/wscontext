"""The `ctx` entry point. Imports only the module of the subcommand that runs.

`hook`, `worker` and `git-hook` are internal commands for the Claude Code and Git hooks:
they take the stdlib-only path and never load argparse, the store commands or the output code.
"""

import argparse
import importlib
import sys
import time
from pathlib import Path

from wscontext.stdio import use_utf8

# Read and admin commands: name -> module with `add_arguments(parser)` and `run(args, store, config)`,
# and the line `ctx --help` says about it. The two groups are what `ctx --help` prints.
EVERYDAY = {
    "init": "set up wscontext in this repository",
    "why": "the sessions behind a line or a file",
    "find": "search past sessions and commits",
    "show": "open one session",
}
SPECIAL = {
    "sessions": "list captured sessions, to browse by branch or file",
    "stats": "see whether capture works, what it holds and whether it is used",
    "doctor": "check the setup when something looks wrong",
    "import": "add Claude Code sessions from before the setup",
    "forget": "remove a session that should not be kept",
    "sync": "share history with a team through a Git remote",
    "uninstall": "switch capture off here, and remove its data if you want",
    "rebuild": "rebuild the search index or the code graph when it looks wrong",
    "map": "see what else a change to some files may concern",
    "after": "the documents to check after a change",
}
COMMANDS = {name: "wscontext.cli.import_" if name == "import" else f"wscontext.cli.{name}"
            for name in (*EVERYDAY, *SPECIAL)}
# Developer tools, run as `ctx dev <name>`; `ctx --help` does not list them.
DEV = {"eval": "wscontext.cli.eval", "stats": "wscontext.cli.dev_stats",
       "ready": "wscontext.cli.ready"}
# Removed commands: name -> the version that removed it, and what to use instead.
_USE_MAP = " `ctx map <file>...` takes its place."
REMOVED = {
    "brief": ("0.8.0", " `ctx sessions` lists the recent sessions."),
    "decisions": ("0.8.0", " The records you accepted are still files in .wscontext/decisions/."),
    "distill": ("0.8.0", " Nothing replaces it: no part of wscontext spends Claude usage by itself."),
    "code": ("0.9.0", _USE_MAP),
    "impact": ("0.9.0", _USE_MAP),
    "meaning": ("0.12.0", " `ctx find` searches by words."),
}
# Read commands that start the throttled background fetch when a sync remote is set (ADR-008).
# They also spawn the `sweep` worker when a session is idle or the last sweep is a day old.
# `ctx stats` is not one: it works offline and changes nothing.
FETCHING = {"why", "sessions", "show", "find", "map", "after", "dev stats"}
# Commands that read history refs: an upgraded repository with no write since still has its
# history under the stage-1 ref until this moves it.
MIGRATING = {"forget", "sync", "sessions", "dev stats"}
INTERNAL = {"hook", "worker", "git-hook"}
# Options before the command name: the launcher's (kept for init and doctor), then the shared ones.
LAUNCHER_OPTIONS = {"--plugin-root", "--plugin-data"}
SHARED_FLAGS = {"--json", "--full"}


def _internal(name: str, argv: list[str]) -> int:
    if name == "hook":
        from wscontext.capture import dispatch
        return dispatch.main(argv)
    if name == "worker":
        from wscontext.capture import worker
        return worker.main(argv)
    from wscontext.githooks import dispatch as githook
    return githook.main(argv)


def _parser(name: str) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog=f"ctx {name}")
    parser.add_argument("--json", action="store_true", help="the same content as JSON")
    parser.add_argument("--limit", type=int, help="show at most this many results")
    parser.add_argument("--full", action="store_true", help="no token budget, full detail")
    return parser


def _usage() -> str:
    lines = ["usage: ctx [--json] [--limit N] [--full] <command> ..."]
    for title, group in (("Everyday", EVERYDAY), ("Special cases", SPECIAL)):
        lines += ["", title, *(f"  {name:<10} {what}" for name, what in group.items())]
    return "\n".join([*lines, "", "`ctx <command> --help` lists the options of a command."])


def _log_call(store, config, argv: list[str], reply, started: float) -> None:
    """One `ctx-calls` line per call, with the session whose shell ran it, when one did; the stats
    join it with the hook-side line."""
    from wscontext.adapters.claude_home import calling_session
    from wscontext.logs import CTX_CALLS_LOG, append_log, now_iso
    session = calling_session()
    try:
        append_log(store, config, CTX_CALLS_LOG, {
            **({"session_id": session} if session else {}),
            "ts": now_iso(), "source": "cli", "cwd": str(Path.cwd()), "argv": argv, "exit": reply.code,
            "ms": round((time.monotonic() - started) * 1000),
            "output_bytes": len(reply.text.encode("utf-8", "backslashreplace")),
            "results": reply.results, "flags": reply.flags})
    except (OSError, UnicodeError):  # an argument that is not text cannot be logged
        pass


def _spawn(store, args: list[str]) -> None:
    """Detached and unawaited; the worker applies its own throttle."""
    from wscontext.capture import worker
    try:
        worker.spawn_worker(args, store.root)
    except OSError:
        pass


def _migrate(store) -> None:
    from wscontext.gitutil import GitError
    from wscontext.history.branch import migrate_legacy
    try:
        migrate_legacy(store)
    except (GitError, OSError):
        pass


def main(argv: list[str] | None = None) -> int:
    use_utf8()
    argv = list(sys.argv[1:] if argv is None else argv)
    lead: list[str] = []
    launcher: dict[str, str] = {}
    while argv and argv[0].startswith("-"):
        option = argv.pop(0)
        if option in LAUNCHER_OPTIONS:
            if argv:
                launcher[option.removeprefix("--plugin-").replace("-", "_")] = argv.pop(0)
        elif option == "--limit" and argv:
            lead += [option, argv.pop(0)]
        elif option in SHARED_FLAGS:
            lead.append(option)
        elif option in ("-h", "--help"):
            print(_usage())
            return 0
        else:
            print(_usage(), file=sys.stderr)
            return 2
    if not argv:
        print(_usage(), file=sys.stderr)
        return 2
    name, rest = argv[0], argv[1:]
    if name in INTERNAL:
        return _internal(name, rest)
    if name in REMOVED or name == "eval":
        if name in REMOVED:
            version, instead = REMOVED[name]
            text = f"`ctx {name}` was removed in {version}.{instead}"
        else:
            text = "`ctx eval` is a developer tool since 0.8.0: run `ctx dev eval`."
        if "--json" in [*lead, *rest]:
            import json
            print(json.dumps({"error": text}))
        else:
            print(f"ctx: {text}", file=sys.stderr)
        return 2
    path, called = COMMANDS.get(name), [name, *rest]
    if name == "dev":
        if not rest or rest[0] not in DEV:
            print(f"usage: ctx dev {'|'.join(DEV)} ...", file=sys.stderr)
            return 2
        name, path, rest = f"dev {rest[0]}", DEV[rest[0]], rest[1:]
    if path is None:
        print(f"ctx: unknown command {name!r}\n{_usage()}", file=sys.stderr)
        return 2
    module = importlib.import_module(path)
    parser = _parser(name)
    module.add_arguments(parser)
    args = parser.parse_args([*lead, *rest])
    args.plugin_root, args.plugin_data = launcher.get("root"), launcher.get("data")
    started = time.monotonic()

    from wscontext.cli.output import error
    from wscontext.config import load_config
    from wscontext.gitutil import GitError
    from wscontext.redact.account import with_account_ids
    from wscontext.store.paths import StorePaths
    try:
        store = StorePaths.resolve(Path.cwd())
    except (GitError, OSError):
        here = Path.cwd()
        # outside Git `ctx dev ready` says `off`; a repository that Git cannot read is a failure
        if name == "dev ready" and not any((d / ".git").exists() for d in (here, *here.parents)):
            reply = module.off(args.json)
        else:
            reply = error("not inside a Git repository", args.json)
        store = None
    else:
        config = with_account_ids(load_config(store.root), store)
        if name in FETCHING and config.sync.remote:
            _spawn(store, ["fetch", "ctx", "", str(store.root)])
        if name in FETCHING:
            from wscontext.capture.state import sweep_due
            if sweep_due(store, config):
                _spawn(store, ["sweep", "", "", str(store.root)])
        if name in MIGRATING:
            _migrate(store)
        reply = module.run(args, store, config)
    # Errors go to stderr, except as JSON, which a caller parses from stdout.
    print(reply.text, file=sys.stderr if reply.code and not (args.json or reply.report) else sys.stdout)
    if store is not None and reply.log:
        _log_call(store, config, called, reply, started)
    return reply.code


if __name__ == "__main__":
    sys.exit(main())
