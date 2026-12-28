"""`ctx doctor`: the setup checklist, one line per item with the fix for each failure."""

import json
import os
import re
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from wscontext.capture.state import CAPTURE_KEY, setup_state
from wscontext.cli.init import claude_block, current_block, launcher_path
from wscontext.cli.output import Reply
from wscontext.config import Config, ignored_settings
from wscontext.graph import build, db as graph_db, start
from wscontext.graph.languages import load_parts
from wscontext.githooks.install import (CHAINED_SUFFIX, HOOKS, _is_shim, hooks_dir, manual_line,
                                        shim_launcher)
from wscontext.gitutil import GitError, git
from wscontext.history.branch import HISTORY_REF, LEGACY_REF, read_tip
from wscontext.history.sync import legacy_tracking_ref, read_sync_state
from wscontext.logs import HOOKS_LOG
from wscontext.stats.data import _index, collect, read_log
from wscontext.stats.render import _warning_line, unknown_line
from wscontext.store.paths import StorePaths
from wscontext.store.records import read_session

OK, WARN, FAIL = "ok", "warn", "fail"
# a hook line that runs `post-commit` and throws its error output, the notice, away
SILENT_POST_COMMIT = re.compile(r"git-hook post-commit\b[^;|\n]*?(?:2>&1|2>\s*/dev/null|&>)")
REINIT = "run `ctx init` in this repository"


def _shim_launchers(directory: Path) -> dict[str, str | None]:
    out: dict[str, str | None] = {}
    for hook in HOOKS:
        path = directory / hook
        if _is_shim(path):
            out[hook] = shim_launcher(path.read_bytes())
    return out


def _plugin(args) -> list[dict]:
    root = Path(args.plugin_root) if args.plugin_root else None
    if root is None:
        return [_item("plugin", WARN, "not run through the plugin launcher",
                      "run `ctx doctor` as the plugin's `ctx` command")]
    try:
        version = json.loads((root / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))["version"]
    except (OSError, ValueError, KeyError):
        version = "unknown"
    items = [_item("plugin", OK, f"version {version} at {root}")]
    data = Path(args.plugin_data) if args.plugin_data else None
    if data is not None:
        stamp = data / "venv" / ".lock-hash"
        ready = stamp.exists() and stamp.read_text(encoding="utf-8").startswith(f"{root.as_posix()} ")
        items.append(_item("environment", OK if ready else FAIL,
                           f"uv environment ready in {data / 'venv'}" if ready else
                           f"uv environment in {data / 'venv'} is missing or out of date",
                           "run any `ctx` command from the plugin; it builds the environment (needs uv and network)"))
    return items


def _item(name: str, status: str, detail: str, fix: str = "") -> dict:
    return {"check": name, "status": status, "detail": detail, **({"fix": fix} if status != OK else {})}


def _repository(store: StorePaths, state: str) -> dict:
    if state == "off":
        return _item("repository", FAIL, f"capture is switched off by `ctx uninstall` (Git config {CAPTURE_KEY})",
                     f"{REINIT} to capture here again")
    if state == "none":
        return _item("repository", FAIL, "not set up, so nothing is captured: .wscontext/config.toml is missing",
                     REINIT)
    if (store.committed / "config.toml").is_file():
        return _item("repository", OK, "set up, .wscontext/config.toml present")
    return _item("repository", OK, "set up; this checkout has no .wscontext/config.toml, so the defaults apply")


def _git_hooks(args, store: StorePaths) -> list[dict]:
    directory, managed = hooks_dir(store.root)
    if not managed:
        return [_item("git hooks", WARN, f"{directory} is not wscontext's to edit",
                      f"{REINIT} and add the lines it prints to the hooks there")]
    found = _shim_launchers(directory)
    missing = [h for h in HOOKS if h not in found]
    if not found:
        return [_item("git hooks", FAIL, "not installed", REINIT)]
    items = [_item("git hooks", OK if not missing else FAIL,
                   f"{len(found)} of {len(HOOKS)} installed" + (f"; missing: {', '.join(missing)}" if missing else ""),
                   REINIT)]
    chained = [h for h in found if (directory / (h + CHAINED_SUFFIX)).exists()]
    items.append(_item("chained hooks", OK, ", ".join(chained) if chained else "no existing hooks to chain"))
    stable = launcher_path(args.plugin_data) if args.plugin_data else None
    for path in sorted({p for p in found.values() if p}):
        problem = fix = ""
        if not os.access(path, os.X_OK):
            problem, fix = "does not exist or is not executable", REINIT
        elif "/plugins/cache/" in path.replace("\\", "/"):
            problem, fix = "points into the versioned plugin cache and stops working after a plugin update", REINIT
        elif stable is not None and Path(path) != stable:
            problem, fix = f"is not this plugin's stable launcher {stable}", REINIT
        else:
            # the stable launcher keeps `plugin-root` beside its `bin/`; a custom launcher has none
            record = Path(path).parent.parent / "plugin-root"
            named = record.read_text(encoding="utf-8") if record.exists() else None
            if named is not None and not (Path(named) / "bin" / "ctx").exists():
                problem, fix = (f"names a plugin root that is gone ({named})",
                                "run any `ctx` command from the plugin, which refreshes it")
        items.append(_item("git hook launcher", FAIL if problem else OK, f"{path} {problem}".strip(), fix))
    if None in found.values():
        items.append(_item("git hook launcher", FAIL, "a shim has no launcher path", REINIT))
    return items


def _commit_notice(args, store: StorePaths) -> list[dict]:
    """A `post-commit` file that cannot print the notice; nothing when there is none."""
    directory, managed = hooks_dir(store.root)
    files = [directory / "post-commit"]
    if not managed and directory.name == "_":  # husky keeps the user's own hooks one folder up
        files.append(directory.parent / "post-commit")
    for path in files:
        # in wscontext's own folder only its shim counts: a missing one is already reported
        if managed and not _is_shim(path):
            continue
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        if not any(SILENT_POST_COMMIT.search(x) for x in lines if not x.lstrip().startswith("#")):
            continue
        if managed:
            fix = f"the next Claude Code session start here renews it, or {REINIT}"
        else:
            fix = f"{REINIT}, then put the post-commit line it prints in place of the old one in that file"
            if args.plugin_data:
                line = manual_line("post-commit", launcher_path(args.plugin_data), sys.platform)
                fix += f":\n              {line}"
        return [_item("commit notice", WARN, f"{path} throws away the notice after a commit", fix)]
    return []


def _runs(check: str, runs: list[dict]) -> dict:
    """What the hook log says about these runs, with the last error of a failed one."""
    failed = [r for r in runs if r.get("ok") is False]
    detail = f"{len(runs)} runs, {len(failed)} failed, last {runs[-1].get('ts')}"
    if failed:
        error = " ".join(str(failed[-1].get("error") or "no reason recorded").split())
        detail += f"; last error, in {failed[-1].get('event')} at {failed[-1].get('ts')}: {error}"
    return _item(check, WARN if failed else OK, detail,
                 "one failure can be passing; if it happens again, report the error above")


def _claude_hooks(store: StorePaths) -> dict:
    runs = [r for r in read_log(store, HOOKS_LOG, None)
            if not str(r.get("event", "")).startswith(("git:", "worker:git-", "worker:graph"))]
    if not runs:
        return _item("claude code hooks", WARN, "no run recorded in this repository",
                     "start a Claude Code session here; if still empty, check the plugin is enabled (`/plugin`) and `/hooks` lists wscontext")
    return _runs("claude code hooks", runs)


def _git_workers(store: StorePaths) -> list[dict]:
    """The workers of the Git hooks, and the Git hooks and the graph worker when one failed."""
    runs = read_log(store, HOOKS_LOG, None)
    workers = [r for r in runs if str(r.get("event", "")).startswith("worker:git-")]
    hooks = [r for r in runs if str(r.get("event", "")).startswith("git:")]
    graph = [r for r in runs if r.get("event") == "worker:graph"]
    items = [_runs("git workers", workers) if workers else _item("git workers", OK, "no run recorded")]
    return items + [_runs(check, runs) for check, runs in (("git hook runs", hooks), ("graph worker", graph))
                    if any(r.get("ok") is False for r in runs)]


def _store(store: StorePaths) -> dict:
    probe = store.local
    while not probe.exists():
        probe = probe.parent
    ok = os.access(probe, os.W_OK)
    return _item("store", OK if ok else FAIL, f"{store.local}" + ("" if store.local.exists() else " (created on first capture)"),
                 f"make {probe} writable")


def _sync(store: StorePaths, config: Config) -> dict:
    remote = config.sync.remote
    if remote is None:
        return _item("sync", OK, "off (optional): history stays on this machine")
    if remote not in git("remote", cwd=store.root).split():
        return _item("sync", FAIL, f"[sync] remote {remote!r} is not a Git remote name",
                     "run `ctx sync --setup --remote <name>`")
    state = read_sync_state(store)
    failed = [(what, state[what]) for what in ("fetch", "push")
              if isinstance(state.get(what), dict) and state[what].get("ok") is False]
    if failed:
        text = "; ".join(f"last {what} failed at {e.get('ts')}: {e.get('error') or 'no reason recorded'}"
                         for what, e in failed)
        return _item("sync", FAIL, text, "run `ctx sync` in a terminal")
    return _item("sync", OK, f"sharing through {remote}")


def _fts5() -> dict:
    conn = sqlite3.connect(":memory:")
    try:
        conn.execute("CREATE VIRTUAL TABLE t USING fts5(x)")
    except sqlite3.Error:
        return _item("search engine", FAIL,
                     f"SQLite {sqlite3.sqlite_version} in this Python has no FTS5, so `ctx find` cannot run",
                     "use a Python build whose SQLite includes FTS5 (the python.org, uv and Homebrew builds do)")
    finally:
        conn.close()
    return _item("search engine", OK, f"SQLite {sqlite3.sqlite_version} with FTS5")


def _has_copy(store: StorePaths, session_id: str) -> bool:
    """Whether a transcript copy was made: a raw copy exists, or finalization recorded its size
    (the record outlives pruning of raw/; SessionStart writes a record before any copy)."""
    if any((store.raw / "sessions").glob(f"*-{session_id}.jsonl")):
        return True
    try:
        return read_session(store, session_id).transcript_bytes is not None
    except (OSError, ValueError):
        return False


def _search_index(store: StorePaths) -> dict:
    ix = _index(store)
    if not ix["present"]:
        if any(_has_copy(store, f.stem) for f in (store.records / "sessions").glob("*.json")):
            return _item("search index", WARN, "missing, although sessions are captured",
                         "run `ctx rebuild` (or any `ctx find`, which builds what is missing)")
        return _item("search index", OK, "not built yet: built on the first capture")
    detail = (f"{ix['sessions']} sessions, {ix['commits']} commits; "
              f"lag {ix['lag']} sources behind captured history")
    return _item("search index", OK if not ix["lag"] else WARN, detail,
                 "the next capture or `ctx find` refreshes it; `ctx rebuild` rebuilds it from scratch")


def _history_layout(store: StorePaths, config: Config) -> dict:
    notes = []
    if read_tip(store, LEGACY_REF):
        notes.append(f"local stage-1 branch {LEGACY_REF} still exists; it moves into {HISTORY_REF} "
                     "on the next capture or `ctx sync`")
    remote = config.sync.remote
    if remote and read_tip(store, legacy_tracking_ref(remote)):
        notes.append(f"{remote} still has the stage-1 branch {LEGACY_REF} (as of the last fetch); "
                     "the next `ctx sync` push removes it once local history contains it")
    if notes:
        return _item("history ref", WARN, "; ".join(notes),
                     "run `ctx sync` to finish the move" if remote else "any capture finishes the move")
    return _item("history ref", OK, f"{HISTORY_REF}" + ("" if read_tip(store) else " (no history yet)"))


def _block(store: StorePaths) -> dict:
    path = store.root / "CLAUDE.md"
    block = current_block(path.read_text(encoding="utf-8", errors="replace")) if path.exists() else None
    if block is None:
        return _item("claude.md block", WARN, "no wscontext block in CLAUDE.md", REINIT)
    if block != claude_block():
        return _item("claude.md block", WARN, "the block is out of date", f"{REINIT}, which replaces it")
    return _item("claude.md block", OK, "up to date")


def _settings(store: StorePaths) -> list[dict]:
    """A note for each group of settings in the file that have no effect, those changed from their
    default first."""
    found: dict[tuple[str, str], list[str]] = {}
    for name, state in ignored_settings(store.root).items():
        # the version that stopped reading it
        since = "0.12.0" if name == "graph.plan_hint" else "0.8.0"
        found.setdefault((state, "" if state == "unknown" else since), []).append(name)
    notes = {"changed": "changed from the default, but without effect since {}",
             "unknown": "not a setting of wscontext, so without effect",
             "default": "at the default, and without effect since {}"}
    items = []
    for state, meaning in notes.items():
        for (_, since), names in sorted(item for item in found.items() if item[0][0] == state):
            items.append(_item("settings", OK, f"{meaning.format(since)}: {', '.join(names)}"
                               + ("; `retrieval.enabled = false` now only keeps the commit notice and the first-prompt brief off: delete the line to get them"
                                  if state == "changed" and "retrieval.enabled" in names else "")))
    return items


def _parser() -> dict:
    try:
        import tree_sitter
    except ImportError:
        return _item("code parser", WARN, "tree-sitter is not installed, so the code graph cannot be built",
                     "run any `ctx` command from the plugin; it builds the environment (needs uv and network)")
    return _item("code parser", OK, f"tree-sitter {getattr(tree_sitter, '__version__', 'installed')}")


def _languages(config: Config) -> list[dict]:
    _, failed = load_parts(config.graph.languages)
    return [_item(f"language {name}", WARN, "its grammar is unavailable",
                  "run any `ctx` command from the plugin to rebuild its environment; "
                  "the other languages keep working") if name in failed else
            _item(f"language {name}", OK, "on") for name in sorted(config.graph.languages)]


def _graph_worker_runs(store: StorePaths) -> bool:
    for path, stale_after in ((start.claim_path(store), start.CLAIM_STALE_SECONDS),
                              (graph_db.lock_path(store), build.LOCK_STALE_SECONDS)):
        try:
            if time.time() - path.stat().st_mtime <= stale_after:
                return True
        except OSError:
            pass
    return False


def _graph(store: StorePaths, config: Config) -> dict:
    running = _graph_worker_runs(store)
    try:
        conn = graph_db.connect(store, readonly=True)
    except graph_db.GraphUnavailable:
        if running:
            return _item("code graph", OK, "being built in the background")
        missing = ("not built" if not graph_db.db_path(store).exists() else
                   "in the format of another version, or damaged")
        return _item("code graph", WARN, missing, "run `ctx rebuild --graph`")
    try:
        summary = graph_db.summary(conn)
        behind = start.behind(store, conn)
    except sqlite3.DatabaseError:
        return _item("code graph", WARN, "cannot be read", "run `ctx rebuild --graph`")
    finally:
        conn.close()
    last = summary["last_refresh"] or summary["last_build"]
    age = "never refreshed"
    if last:
        seconds = (datetime.now(timezone.utc) - datetime.fromisoformat(last["at"].replace("Z", "+00:00"))).total_seconds()
        age = "last refresh " + (f"{int(seconds // 86400)} d ago" if seconds >= 86400 else
                                 f"{int(seconds // 3600)} h ago" if seconds >= 3600 else f"{int(seconds // 60)} min ago")
    files = sum(c["files"] for c in summary["by_language"].values())
    try:
        changed = build.changed_files(store, config)
    except Exception:
        changed = None
    stale = "stale files unknown" if changed is None else f"{changed} stale file{'s' * (changed != 1)}"
    if behind:
        stale += ", behind the current commit"
    if running:
        stale += ", being refreshed in the background"
    return _item("code graph", OK if running or not (changed or behind) else WARN, f"{files} files, {age}, {stale}",
                 "the next commit or `ctx map` refreshes it; `ctx rebuild --graph` rebuilds it")


def _measured(store: StorePaths, config: Config) -> list[dict]:
    """The size limits, and the transcript entries of recent sessions this wscontext does not know."""
    try:
        figures = collect(store, config, None)
    except (GitError, OSError):
        return [_item("size limits", WARN, "could not measure the store",
                      "check that the repository's wscontext folder under .git can be read")]
    unknown = figures["unknown_entries"]
    entries = _item("transcript entries", OK, "all known in recent sessions") if unknown is None else \
        _item("transcript entries", WARN, unknown_line(unknown),
              "update wscontext; the stored copy keeps these entries meanwhile")
    return [entries, *([_item("size limits", WARN, _warning_line(w), "lower `capture.tool_result_max_chars` to cut long tool results, "
                              "or `retention.raw_days` to keep local copies for less time") for w in figures["warnings"]]
                       or [_item("size limits", OK, "no session or store over its limit")])]


def _stale_tracking(store: StorePaths) -> list[dict]:
    remotes = set(git("remote", cwd=store.root).split())
    stale: dict[str, list[str]] = {}
    for ref in git("for-each-ref", "--format=%(refname)", "refs/wscontext/remotes/", cwd=store.root).split():
        name, _, leaf = ref.removeprefix("refs/wscontext/remotes/").rpartition("/")
        if leaf in ("history", "legacy-history") and name not in remotes:
            stale.setdefault(name, []).append(ref)
    return [_item("tracking refs", WARN, f"{', '.join(refs)} track remote {name!r}, which no longer exists",
                  " && ".join(f"git update-ref -d {r}" for r in refs)) for name, refs in stale.items()]


def add_arguments(parser) -> None:
    pass


def run(args, store: StorePaths, config: Config) -> Reply:
    state = setup_state(store)
    items = _plugin(args)
    items.append(_repository(store, state))
    items += _git_hooks(args, store)
    if state == "on" and config.graph.commit_notice:
        items += _commit_notice(args, store)
    if state == "on":  # elsewhere the hooks do nothing, so their runs say nothing
        items.append(_claude_hooks(store))
    items += [*_git_workers(store), _store(store), _sync(store, config)]
    if state == "on":
        items += [_parser(), *_languages(config), _graph(store, config), _fts5(), _search_index(store), _history_layout(store, config),
                  _block(store), *_settings(store), *_measured(store, config), *_stale_tracking(store)]
    code = int(any(i["status"] == FAIL for i in items))
    if args.json:
        return Reply(json.dumps({"command": "ctx doctor", "ok": not code, "checks": items}, indent=2), code, report=True)
    lines = []
    for i in items:
        lines.append(f"[{i['status'].upper():>4}] {i['check']}: {i['detail']}")
        if "fix" in i:
            lines.append(f"       fix: {i['fix']}")
    return Reply("\n".join(lines), code, report=True)
