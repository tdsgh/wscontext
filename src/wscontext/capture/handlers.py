"""One handler per Claude Code hook event. Each is cheap: heavy work goes to the worker."""

from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

from wscontext.capture import brief, plan_hint, worker
from wscontext.capture.kinds import ctx_call_key, ctx_invocations, tool_kind
from wscontext.capture.state import (active_path, drop_edits, edits_path, git_author, git_value,
                                     read_json, sweep_due, turn_state_path, update_json,
                                     worktree_key)
from wscontext.cli.output import estimate_tokens
from wscontext.config import Config
from wscontext.githooks.install import renew_post_commit
from wscontext.gitutil import GitError, git
from wscontext.graph import start
from wscontext.logs import CTX_CALLS_LOG, append_log, now_iso
from wscontext.redact.redactor import redact_text
from wscontext.store import notices
from wscontext.store.paths import StorePaths
from wscontext.store.records import RecordError, SessionRecord, read_session, write_session

EDIT_TOOLS = {"Edit", "MultiEdit", "Write", "NotebookEdit"}


def _spawn(store: StorePaths, action: str, payload: dict) -> None:
    worker.spawn_worker([action, payload["session_id"], str(payload.get("transcript_path", "")),
                         str(store.root)], store.root)


def _update_state(store: StorePaths, config: Config, payload: dict,
                  change: Callable[[dict], None] = lambda d: None) -> None:
    """Change the session's turn state; every write also records where its transcript is."""
    transcript = payload.get("transcript_path")

    def apply(d: dict) -> None:
        if isinstance(transcript, str) and transcript:
            d["transcript"] = transcript
        change(d)

    update_json(turn_state_path(store, payload["session_id"]), apply, config)


def session_start(store: StorePaths, config: Config,
                  payload: dict) -> tuple[None, dict[str, str]]:
    """Returns no text and the pending notices by kind, which are taken."""
    sid = payload["session_id"]
    try:
        read_session(store, sid)  # resume, clear and compact keep the original record
    except (OSError, RecordError):
        write_session(store, SessionRecord(
            session_id=sid, author=git_author(store),
            branch=git_value(store, "rev-parse", "--abbrev-ref", "HEAD"),
            worktree=str(store.root), head_start=git_value(store, "rev-parse", "HEAD"),
            started_at=now_iso()), config)
    update_json(active_path(store),
                lambda d: d.setdefault(worktree_key(store, config), {}).setdefault(sid, now_iso()),
                config)
    _update_state(store, config, payload)
    if config.sync.remote:
        _spawn(store, "fetch", payload)
    if sweep_due(store, config):
        worker.spawn_worker(["sweep", "", "", str(store.root)], store.root)
    if not start.usable(store):
        start.start_worker(store)
    try:
        renew_post_commit(store.root, store.local.parent)
    except Exception:
        pass  # the old hook file still works, without the notice after a commit
    return None, notices.take_by_kind(store, config)


def user_prompt_submit(store: StorePaths, config: Config,
                       payload: dict) -> tuple[str | None, dict[str, str]]:
    """Returns the prompt brief on a session's first prompt, or None, and the pending notices
    by kind."""
    sid = payload["session_id"]
    key = worktree_key(store, config)

    def start(d: dict) -> None:
        d.setdefault("turns", []).append({"started_at": now_iso(), "ended_at": None})

    first = not read_json(turn_state_path(store, sid)).get("turns")
    if first:
        try:
            first = not read_session(store, sid).turns  # a continued session had its brief
        except (OSError, RecordError):
            pass
    # The turn first, then the check: a sweep running now sees the turn and keeps the session,
    # or has already dropped it and the check puts it back.
    _update_state(store, config, payload, start)
    sessions = read_json(active_path(store)).get(key)
    if not isinstance(sessions, dict) or sid not in sessions:
        # finalized after going idle, and continued without a new SessionStart
        update_json(active_path(store), lambda d: d.setdefault(key, {}).setdefault(sid, now_iso()),
                    config)
    prompt = payload.get("prompt")
    result = None
    if first and isinstance(prompt, str) and prompt:
        try:
            result = brief.build_prompt(store, config, sid, prompt)
        except Exception:
            pass  # no prompt brief; the turn is still recorded
    if result:
        text, sessions = result
        _update_state(store, config, payload, lambda d: d.update(
            prompt_brief_tokens=d.get("prompt_brief_tokens", 0) + estimate_tokens(text),
            prompt_brief_sessions=list(dict.fromkeys([*d.get("prompt_brief_sessions", []),
                                                      *sessions]))))
        return text, notices.take_by_kind(store, config)
    return None, notices.take_by_kind(store, config)


def _record_edit(store: StorePaths, config: Config, sid: str, path: Path) -> None:
    """Put an edit on the list of uncommitted ones, under the worktree that holds the file."""
    folder = next(p for p in path.parents if p.is_dir())  # the file's own may be gone by now
    try:
        tree = StorePaths.resolve(folder)
        rel = path.relative_to(tree.root.resolve()).as_posix()
    except (GitError, ValueError):
        return  # in no working tree
    if tree.local != store.local:
        return  # another repository
    # redacted here, as the writer does: a raw key would replace the stored one and its sessions
    key, name = worktree_key(tree, config), redact_text(rel, config)[0]
    at = datetime.now(timezone.utc).isoformat()
    update_json(edits_path(store),
                lambda d: d.setdefault(key, {}).setdefault(name, {}).update({sid: at}), config)
    # This hook runs in the background: a quick commit may have taken the edit before it was listed.
    if not git("--literal-pathspecs", "status", "--porcelain", "--ignored",
               "--untracked-files=all", "--", rel, cwd=tree.root):
        drop_edits(store, config, lambda *edit: edit == (key, name, sid, at))


def post_tool_use(store: StorePaths, config: Config, payload: dict) -> None:
    name = str(payload.get("tool_name", "unknown"))
    tool_input = payload.get("tool_input")
    tool_input = tool_input if isinstance(tool_input, dict) else {}
    command = tool_input.get("command") if isinstance(tool_input.get("command"), str) else None
    kind = tool_kind(name, command)
    calls = ctx_invocations(command) if kind == "ctx" and command else []
    edited = None
    if name in EDIT_TOOLS:
        edited = tool_input.get("file_path") or tool_input.get("notebook_path")

    def count(d: dict) -> None:
        tools = d.setdefault("tool_calls", {})
        tools[kind] = tools.get(kind, 0) + 1
        for sub, argv in calls:
            ctx = d.setdefault("ctx_calls", {})
            key = ctx_call_key(sub, argv)
            ctx[key] = ctx.get(key, 0) + 1
        if isinstance(edited, str):
            try:
                rel = Path(edited).resolve().relative_to(store.root.resolve()).as_posix()
            except ValueError:
                return  # outside the repository: not recorded
            if rel not in d.setdefault("files", []):
                d["files"].append(rel)

    _update_state(store, config, payload, count)
    if isinstance(edited, str):
        _record_edit(store, config, payload["session_id"], Path(edited).resolve())
    response = payload.get("tool_response")
    out = response.get("stdout") if isinstance(response, dict) else response
    for _, argv in calls:
        append_log(store, config, CTX_CALLS_LOG, {
            "ts": now_iso(), "source": "hook", "session_id": payload["session_id"],
            "cwd": payload.get("cwd"), "argv": argv,
            "output_bytes": len(out.encode("utf-8", "replace")) if isinstance(out, str) else None})


def give_plan_hint(store: StorePaths, config: Config, payload: dict) -> str | None:
    """Returns the hint for a plan that Claude just wrote, once for each plan; one that got none may
    get it after a later edit. A second hook on `PostToolUse`, which Claude Code waits for:
    `post_tool_use` counts the tool call."""
    plan = plan_hint.plan_file(config, payload)
    if plan is None:
        return None
    name = redact_text(str(plan), config)[0]
    if name in read_json(turn_state_path(store, payload["session_id"])).get("hinted_plans", []):
        return None
    text = plan_hint.build(store, plan, Path(payload.get("cwd") or "."))
    if text is None:
        return None
    first = False

    def mark(d: dict) -> None:
        nonlocal first
        plans = d.setdefault("hinted_plans", [])
        first = name not in plans  # another edit may have had the hint meanwhile
        if first:
            plans.append(name)

    _update_state(store, config, payload, mark)
    return text if first else None


def stop(store: StorePaths, config: Config, payload: dict) -> None:
    def close(d: dict) -> None:
        turns = d.get("turns")
        if turns and turns[-1].get("ended_at") is None:
            turns[-1]["ended_at"] = now_iso()

    _update_state(store, config, payload, close)
    _spawn(store, "copy", payload)


def close_session(store: StorePaths, config: Config, sid: str) -> None:
    """Take a session off the list of active ones."""

    def drop(d: dict) -> None:
        key = worktree_key(store, config)
        sessions = d.get(key, {})
        sessions.pop(sid, None)
        if not sessions:
            d.pop(key, None)

    update_json(active_path(store), drop, config)


def session_end(store: StorePaths, config: Config, payload: dict) -> None:
    close_session(store, config, payload["session_id"])
    _spawn(store, "final", payload)


def pre_compact(store: StorePaths, config: Config, payload: dict) -> None:
    _update_state(store, config, payload)
    if config.capture.precompact_snapshot:
        _spawn(store, "snapshot", payload)


HANDLERS = {
    "sessionstart": session_start,
    "userpromptsubmit": user_prompt_submit,
    "posttooluse": post_tool_use,
    "planhint": give_plan_hint,
    "stop": stop,
    "sessionend": session_end,
    "precompact": pre_compact,
}
