"""The one screen of `ctx stats`. Read-only and offline: it reads the store, the host logs and local
refs, and never fetches, refreshes an index or starts a worker."""

import json
from datetime import datetime, timedelta, timezone

from wscontext.capture.state import commit_notices_path, read_json, setup_state, turn_state_path
from wscontext.cli.data import parse_time
from wscontext.config import Config
from wscontext.history.sync import read_sync_state
from wscontext.logs import HOOKS_LOG
from wscontext.stats import data, queries
from wscontext.stats.render import share, size, unknown_line
from wscontext.store.paths import StorePaths

FAILURE_DAYS = 7
USE_DAYS = 30
# the commands that look something up; setup, health and developer commands are not use
# `code` and `impact` are removed commands; their calls in an old log still count
LOOKUPS = frozenset({"why", "find", "show", "sessions", "map", "after", "code", "impact"})


def _disk_bytes(store: StorePaths) -> int:
    total = 0
    for path in store.local.rglob("*"):
        try:
            if path.is_file():
                total += path.stat().st_size
        except OSError:
            continue
    return total


def collect(store: StorePaths, config: Config, since: datetime | None) -> dict:
    """The values of the screen. `since` moves only the window of the `used` values."""
    now = datetime.now(timezone.utc)
    start = since or now - timedelta(days=USE_DAYS)
    capture = setup_state(store)
    failures = sum(r.get("ok") is False for r in data.read_log(
        store, HOOKS_LOG, now - timedelta(days=FAILURE_DAYS)))

    sessions = data.window_sessions(store, None)
    last, briefs, hints = None, 0, 0
    for rec in sessions:
        state = read_json(turn_state_path(store, rec.session_id))
        turns = [*state.get("turns", []), *({"started_at": t.started_at, "ended_at": t.ended_at}
                                           for t in rec.turns)]
        stamps = [rec.started_at, rec.ended_at, *(t.get(k) for t in turns for k in ("started_at", "ended_at"))]
        last = max([t for t in (parse_time(s) for s in stamps) if t] + ([last] if last else []), default=None)
        if data.in_window(rec.started_at, start):
            briefs += bool(rec.prompt_brief_tokens or state.get("prompt_brief_tokens"))
            # the record holds the hints of finished runs, the turn state those of an open one
            hints += (rec.plan_hints or 0) + len(state.get("hinted_plans", []))
    lookups = [c for c in queries.join_calls(store, start) if c["command"] in LOOKUPS]
    claude = sum(c["session_id"] is not None for c in lookups)
    notices = sum(data.in_window(n.get("at"), start)
                  for n in read_json(commit_notices_path(store)).get("notices", []))

    problems = []

    def problem(what: str, command: str) -> None:
        problems.append({"problem": what, "command": command})

    if capture != "on":
        problem("capture is switched off in this clone" if capture == "off" else
                "this repository is not set up", "ctx init")
    if failures:
        problem(f"{_count(failures, 'hook or worker run')} failed in the last {FAILURE_DAYS} days",
                "ctx doctor")
    push = read_sync_state(store).get("push") if config.sync.remote else None
    if isinstance(push, dict) and push.get("ok") is False:
        problem(f"the last push of the shared history failed at {push.get('ts')}", "ctx sync")
    if unknown := data.recent_unknown(store):
        problem(f"{unknown_line(unknown)}: update wscontext", "ctx doctor")
    if warnings := data.size_warnings(store, config):
        problem(f"{_count(len(warnings), 'size limit')} exceeded by the stored history", "ctx doctor")

    commits = data._commits(store, None)
    return {"working": {"capture": capture, "failures": failures, "failure_days": FAILURE_DAYS,
                        "last_captured": last.astimezone(timezone.utc).isoformat(timespec="seconds")
                        if last else None},
            "captured": {"sessions": len(sessions), **commits, "disk_bytes": _disk_bytes(store)},
            "used": {"since": start.isoformat(timespec="seconds"), "days": None if since else USE_DAYS,
                     "lookups_by_claude": claude, "lookups_by_you": len(lookups) - claude,
                     "prompt_briefs": briefs, "plan_hints": hints, "commit_notices": notices},
            "problems": problems}


def _count(n: int, word: str) -> str:
    return f"{n} {word}{'s' * (n != 1)}"


def _local(stamp: str) -> str:
    return datetime.fromisoformat(stamp).astimezone().strftime("%Y-%m-%d %H:%M")


def render(figures: dict) -> str:
    w, c, u = figures["working"], figures["captured"], figures["used"]
    failed = f"{_count(w['failures'], 'failure')}" if w["failures"] else "no failures"
    linked = f" ({share(c['linked_share'])})" if c["commits"] else ""
    window = f"last {u['days']} days" if u["days"] else f"since {_local(u['since'])}"
    lines = [f"Working   capture is {'on' if w['capture'] == 'on' else 'off'}; "
             f"{failed} in the last {w['failure_days']} days",
             "          " + (f"last session captured {_local(w['last_captured'])}" if w["last_captured"]
                             else "no session captured yet"),
             f"Captured  {_count(c['sessions'], 'session')}, {_count(c['commits'], 'commit')}, "
             f"{c['linked']} with a link{linked}, {size(c['disk_bytes'])}",
             f"Used      {window}: {_count(u['lookups_by_claude'], 'lookup')} by Claude, "
             f"{u['lookups_by_you']} by you; {_count(u['prompt_briefs'], 'first-prompt brief')}, "
             f"{_count(u['plan_hints'], 'plan hint')}, {_count(u['commit_notices'], 'commit notice')}"]
    lines += [f"Problem   {p['problem']}; run `{p['command']}`" for p in figures["problems"]]
    return "\n".join(lines)


def as_json(figures: dict) -> str:
    return json.dumps({"command": "ctx stats", **figures}, indent=2, ensure_ascii=False)
