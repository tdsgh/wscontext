"""`ctx sync [--setup [--remote NAME] | --status | --dry-run]`: share the history branch.

`ctx sync` and the `pre-push` hook are the only places that push it (ADR-008).
"""

import json
import re
import sys
import tomllib

from wscontext.cli.init import default_config_toml
from wscontext.cli.output import Reply, error
from wscontext.config import Config, load_config
from wscontext.index.db import IndexUnavailable, connect
from wscontext.gitutil import GitError, git
from wscontext.history import sync
from wscontext.history.branch import HISTORY_REF, LEGACY_REF, ls_blobs, read_tip
from wscontext.redact.account import with_account_ids
from wscontext.store.paths import StorePaths
from wscontext.store.records import atomic_write

# `$` matches before `\n` only; the lookahead leaves the `\r` of a CRLF line after the match
SYNC_SECTION = re.compile(r"^[ \t]*\[[ \t]*sync[ \t]*\][ \t]*(#[^\r\n]*)?(?=\r?$)", re.M)
NEXT_SECTION = re.compile(r"^[ \t]*\[", re.M)
REMOTE_VALUE = re.compile(r"""^([ \t]*remote[ \t]*=[ \t]*)("(?:[^"\\\r\n]|\\.)*"|'[^'\r\n]*')""", re.M)


def add_arguments(parser) -> None:
    parser.add_argument("--setup", action="store_true",
                        help="turn sharing on by naming a Git remote")
    parser.add_argument("--remote", help="with --setup: the remote's name, as `git remote` lists it")
    parser.add_argument("--status", action="store_true", help="how far local history is ahead of or behind the remote")
    parser.add_argument("--dry-run", action="store_true", help="fetch into the tracking ref, then list what a sync would bring and send; changes nothing else")


def set_remote(text: str, name: str) -> str:
    """`text` with `[sync] remote` set to `name`, in place or as a new line under `[sync]`; every
    other byte stays. A ValueError when the result would not load back to `name`."""
    eol = "\r\n" if "\r\n" in text else "\n"
    value = json.dumps(name, ensure_ascii=False)
    head = SYNC_SECTION.search(text)
    if head is None:
        sep = "" if not text else (eol if text.endswith("\n") else eol * 2)
        new = f"{text}{sep}[sync]{eol}remote = {value}{eol}"
    else:
        nxt = NEXT_SECTION.search(text, head.end())
        body_end = nxt.start() if nxt else len(text)
        body, found = REMOTE_VALUE.subn(lambda m: m[1] + value, text[head.end():body_end], count=1)
        if not found:
            body = f"{eol}remote = {value}{body}"
        new = text[:head.end()] + body + text[body_end:]
    try:
        back = tomllib.loads(new).get("sync", {}).get("remote")
    except tomllib.TOMLDecodeError as e:
        raise ValueError(f"edited config does not parse: {e}") from None
    if back != name:
        raise ValueError("edited config does not load back to the given remote")
    return new


def _legacy_removed(store: StorePaths, remote: str, before: str | None) -> list[str]:
    """A line when the remote's stage-1 branch was seen at `before` and its tracking ref is gone now."""
    if before is not None and read_tip(store, sync.legacy_tracking_ref(remote)) is None:
        return [f"the stage-1 history branch {LEGACY_REF} was removed from {remote}; "
                f"history now lives at {HISTORY_REF} there"]
    return []


def _setup(args, store: StorePaths) -> Reply:
    remotes = git("remote", cwd=store.root).split()
    name = args.remote
    if name is None:
        if len(remotes) != 1:
            return error("name the remote with --remote; configured remotes: "
                         + (", ".join(remotes) or "none"), args.json)
        name = remotes[0]
    if name not in remotes:
        hint = " (a remote name, not a URL: add it with `git remote add`)" if re.search(r"[/:@.]", name) else ""
        return error(f"{name!r} is not a configured Git remote{hint}; configured: "
                     + (", ".join(remotes) or "none"), args.json)
    path = store.committed / "config.toml"
    text = path.read_bytes().decode("utf-8") if path.exists() else default_config_toml()
    try:
        edited = set_remote(text, name)
    except ValueError as e:
        return error(f"{e}; .wscontext/config.toml is unchanged. Set [sync] remote there by hand", args.json)
    atomic_write(path, edited.encode("utf-8"))
    lines = [f"sync remote set to {name} in .wscontext/config.toml; commit that file so teammates inherit it"]
    legacy = read_tip(store, sync.legacy_tracking_ref(name))
    try:
        changed = sync.fetch(store, with_account_ids(load_config(store.root), store), force=True)
        lines.append("history fetched" + (" and materialized" if changed else ": nothing new"))
        lines += _legacy_removed(store, name, legacy)
    except GitError as e:
        lines.append(f"history fetch failed: {e}")
    lines.append("History is pushed with your own `git push` and by `ctx sync`.")
    return Reply("\n".join(lines))


def _last(state: dict, what: str) -> str:
    entry = state.get(what)
    if not isinstance(entry, dict):
        return f"last {what}: none recorded"
    if entry.get("ok") is False:
        return f"last {what}: {entry.get('ts')} failed ({entry.get('error') or 'no reason recorded'})"
    return f"last {what}: {entry.get('ts')} ok"


def _titles(store: StorePaths, ids: list[str]) -> dict[str, str]:
    """Session titles from the local index, for the IDs it knows; empty without an index."""
    try:
        conn = connect(store, readonly=True)
    except IndexUnavailable:
        return {}
    try:
        return {sid: title for sid in ids for (title,) in
                conn.execute("SELECT title FROM sessions WHERE session_id = ?", (sid,)) if title}
    finally:
        conn.close()


def _outgoing_checkpoints(store: StorePaths, config: Config) -> list[str]:
    """Checkpoint SHAs on the local ref that the tracking ref does not hold."""
    local = read_tip(store)
    theirs = read_tip(store, sync.tracking_ref(config.sync.remote))
    have = ls_blobs(store, theirs) if theirs else {}
    return sorted(p.split("/")[2].removesuffix(".json")
                  for p, (_, sha, _) in (ls_blobs(store, local) if local else {}).items()
                  if p.startswith("records/checkpoints/") and p.endswith(".json")
                  and have.get(p, (None, None))[1] != sha)


def _dry_run(args, store: StorePaths, config: Config) -> Reply:
    try:
        sync.fetch_tracking(store, config.sync.remote)
    except GitError as e:
        return error(f"fetch from {config.sync.remote} failed: {e}", args.json)
    in_sessions, in_checkpoints = sync.incoming(store, config)
    out_sessions, out_checkpoints = sync.pending(store, config), _outgoing_checkpoints(store, config)
    titles = _titles(store, out_sessions)

    def names(ids: list[str]) -> list[str]:
        return [f"  session {sid}" + (f": {titles[sid]}" if sid in titles else "") for sid in ids]

    lines = [f"would fetch: {len(in_sessions)} sessions, {len(in_checkpoints)} commit links",
             *[f"  session {sid}" for sid in in_sessions],
             *[f"  commit {sha[:12]}" for sha in in_checkpoints],
             f"would push: {len(out_sessions)} sessions, {len(out_checkpoints)} commit links",
             *names(out_sessions), *[f"  commit {sha[:12]}" for sha in out_checkpoints]]
    return Reply("\n".join(lines))


TERMINAL_HINT = "; run `ctx sync` in a terminal outside Claude Code"


def run(args, store: StorePaths, config: Config) -> Reply:
    if args.setup:
        return _setup(args, store)
    if config.sync.remote is None:
        return error("sharing is off: no [sync] remote in .wscontext/config.toml. "
                     "Run `ctx sync --setup`", args.json)
    if args.dry_run:
        return _dry_run(args, store, config)
    pending = sync.pending(store, config)
    if args.status:
        status = sync.status(store, config)
        state = sync.read_sync_state(store)
        lines = [f"remote {status.remote}: {status.ahead} ahead, {status.behind} behind (as of the last fetch)",
                 f"sessions a push would send: {len(pending)}" + (": " + ", ".join(pending) if pending else ""),
                 _last(state, "fetch"), _last(state, "push")]
        if read_tip(store, sync.legacy_tracking_ref(config.sync.remote)):
            lines.append(f"{config.sync.remote} still has the stage-1 history branch {LEGACY_REF} "
                         "(as of the last fetch); the next push removes it once local history contains it")
        return Reply("\n".join(lines))
    if read_tip(store) is None:
        return Reply("no history yet: nothing to push")
    hint = "" if sys.stdin.isatty() else TERMINAL_HINT
    legacy = read_tip(store, sync.legacy_tracking_ref(config.sync.remote))
    if sync.push(store, config):
        lines = [f"pushed history to {config.sync.remote} ({len(pending)} sessions sent)",
                 *_legacy_removed(store, config.sync.remote, legacy)]
        return Reply("\n".join(lines))
    return error(f"push to {config.sync.remote} failed; see `git remote -v`, then rerun{hint}", args.json)
