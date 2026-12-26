"""`ctx hook <event>`: read the hook input, run the handler within the time budget, exit 0."""

import json
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

from wscontext.capture.handlers import HANDLERS, close_session
from wscontext.capture.state import active_path, read_json, setup_state, worktree_key
from wscontext.config import Config, load_config
from wscontext.gitutil import GitError, git
from wscontext.redact.account import with_account_ids
from wscontext.logs import HOOKS_LOG, append_log, now_iso
from wscontext.stdio import use_utf8
from wscontext.store.paths import StorePaths, is_safe_name

# Some clients (the VS Code panel) do not show systemMessage, so the agent repeats the notice.
REPEAT_NOTICE = "Start your next reply by repeating this notice to the operator word for word."
NOTICE_FOR_AGENT = ("Start your next reply by repeating this notice to the operator word for word, "
                    "then ask them to run `ctx sync` in a terminal outside Claude Code; "
                    "do not run it yourself.")
AGENT_LINES = {"push-failed": NOTICE_FOR_AGENT}
OUTPUT_EVENTS = {"sessionstart": "SessionStart", "userpromptsubmit": "UserPromptSubmit",
                 "planhint": "PostToolUse"}


def run_budgeted(event: str, work: Callable[[dict, dict], None]) -> dict:
    """Run `work(entry, ctx)` to completion or to its time budget; returns the hook-run log entry.

    `work` puts `store` and `config` into `ctx` as soon as it knows them, so the
    configured budget applies and the entry is logged. It may put hook output into
    `ctx["output"]`; the entry carries it as `output` only when `work` finished inside the
    budget. Never raises.
    """
    started = time.monotonic()
    entry: dict = {"ts": now_iso(), "event": event, "ok": True}
    ctx: dict = {}

    def guarded() -> None:
        try:
            work(entry, ctx)
        except BaseException as e:
            entry["ok"] = False
            entry["error"] = f"{type(e).__name__}: {e}"

    # The budget is configured per repository: the default applies until the config is loaded.
    thread = threading.Thread(target=guarded, daemon=True)
    thread.start()
    while thread.is_alive():
        budget = (ctx["config"] if "config" in ctx else Config()).hooks.time_budget_ms
        if time.monotonic() - started >= budget / 1000:
            entry["ok"] = False
            entry["error"] = f"timeout after {budget} ms"
            break
        thread.join(0.005)
    entry["ms"] = round((time.monotonic() - started) * 1000)
    if "store" in ctx:
        try:
            append_log(ctx["store"], ctx["config"], HOOKS_LOG, dict(entry))
        except BaseException:
            pass
    if entry["ok"] and "output" in ctx:
        entry["output"] = ctx["output"]  # after the log write: the log never holds it
    return entry


def _store_at(cwd: Path) -> StorePaths:
    """The store for the folder a hook names. That is the shell's current folder, and a `cd` can
    leave it inside the Git folder, where Git names no working tree: the call then belongs to the
    working tree of that Git folder."""
    try:
        return StorePaths.resolve(cwd)
    except GitError:
        git_dir = Path(git("rev-parse", "--absolute-git-dir", cwd=cwd).strip())
        link = git_dir / "gitdir"  # a linked worktree's names its `.git` file
        if link.is_file():
            return StorePaths.resolve((git_dir / link.read_text(encoding="utf-8").strip()).parent)
        if git_dir.name != ".git":
            raise
        return StorePaths.resolve(git_dir.parent)


def run(event: str, raw: str) -> dict:
    """Run one Claude Code hook; returns the hook-run log entry. Never raises."""

    def work(entry: dict, ctx: dict) -> None:
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            raise ValueError("hook input is not a JSON object")
        sid = payload.get("session_id")
        entry["session_id"] = sid
        name = event.lower().replace("-", "").replace("_", "")
        handler = HANDLERS.get(name)
        if handler is None:
            raise ValueError(f"unknown hook event {event!r}")
        if not isinstance(sid, str) or not is_safe_name(sid):
            raise ValueError("missing or unsafe session_id")
        store = _store_at(Path(payload.get("cwd") or "."))
        setup = setup_state(store)
        if setup != "on":  # `store` is not in `ctx` yet: no log line either
            # a session that was open when capture went off must not count as active until it goes idle
            if setup == "off" and name == "sessionend":
                config = with_account_ids(load_config(store.root), store)
                if sid in read_json(active_path(store)).get(worktree_key(store, config), {}):
                    close_session(store, config, sid)
            return
        ctx["store"] = store
        ctx["config"] = with_account_ids(load_config(store.root), store)
        out = handler(store, ctx["config"], payload)
        text, notices = out if isinstance(out, tuple) else (out, {})
        result: dict = {}
        if notices:
            result["systemMessage"] = "\n".join(notices.values())
        # The agent's line for each notice sits after the brief, outside its data frame.
        parts = ([text] if isinstance(text, str) and text else []) + [
            f"{n} {AGENT_LINES.get(kind, REPEAT_NOTICE)}" for kind, n in notices.items()]
        if parts:
            result["hookSpecificOutput"] = {
                "hookEventName": OUTPUT_EVENTS[name], "additionalContext": "\n\n".join(parts)}
        if result:
            ctx["output"] = json.dumps(result)

    return run_budgeted(event, work)


def main(argv: list[str]) -> int:
    try:
        entry = run(argv[0] if argv else "", sys.stdin.read())
        if entry.get("output"):
            sys.stdout.write(entry["output"] + "\n")
    except BaseException:
        pass
    return 0


if __name__ == "__main__":
    use_utf8()
    sys.exit(main(sys.argv[1:]))
