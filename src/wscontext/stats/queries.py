"""`ctx` calls: the CLI-side log, joined with the hook-side log."""

from datetime import datetime

from wscontext.capture.kinds import ctx_invocations, drop_redirections, tool_kind
from wscontext.cli.data import parse_time, transcript_turns
from wscontext.logs import CTX_CALLS_LOG
from wscontext.stats.data import percentile, read_log, week_of
from wscontext.store.paths import StorePaths
from wscontext.store.records import SessionRecord

# The hook logs after the tool call returns; the CLI logs when the call ends. They land this close.
JOIN_WINDOW_SECONDS = 60


def _key(argv: list[str]) -> str:
    """argv with shell quoting dropped: the hook side only sees the command text, split on spaces."""
    return " ".join(drop_redirections(" ".join(argv).replace('"', "").replace("'", "").split()))


def _seconds(row: dict) -> float:
    stamp = parse_time(row.get("ts"))
    return stamp.timestamp() if stamp else 0.0


def join_calls(store: StorePaths, since: datetime | None) -> list[dict]:
    """Every logged call, oldest first, with the session that made it.

    A CLI line names that session itself when one ran it. A hook line of the same call pairs with
    it, so the call counts once: first by the same argv, then, within one session, by the same
    command, as the hook sees the text before the shell expands it (`ctx show $id`). Either way
    the two lie within JOIN_WINDOW_SECONDS and nearest in time wins. A CLI line without a session,
    as written before 0.8.0, gets the one of its hook line. A call with neither is a person's.
    """
    rows = read_log(store, CTX_CALLS_LOG, since)
    cli = [r for r in rows if r.get("source") == "cli"]
    hooks = sorted((r for r in rows if r.get("source") == "hook"), key=_seconds)

    def same_argv(c: dict, h: dict) -> bool:
        return (c.get("session_id") in (None, h.get("session_id"))
                and _key(c.get("argv", [])) == _key(h.get("argv", [])))

    def same_command(c: dict, h: dict) -> bool:
        return (c.get("session_id") is not None and c.get("session_id") == h.get("session_id")
                and c.get("argv", [])[:1] == h.get("argv", [])[:1])

    taken: set[int] = set()
    paired: set[int] = set()
    joined: list[dict] = []
    for same in (same_argv, same_command):
        for n, h in enumerate(hooks):
            if n in paired:
                continue
            near = [(abs(_seconds(c) - _seconds(h)), i) for i, c in enumerate(cli)
                    if i not in taken and same(c, h)
                    and abs(_seconds(c) - _seconds(h)) <= JOIN_WINDOW_SECONDS]
            if near:
                i = min(near)[1]
                taken.add(i)
                paired.add(n)
                joined.append({**cli[i], "session_id": h.get("session_id")})
    joined += [{**h, "unmatched": "hook"} for n, h in enumerate(hooks) if n not in paired]
    joined += [c for i, c in enumerate(cli) if i not in taken]
    calls = []
    for row in sorted(joined, key=_seconds):
        argv = [str(a) for a in row.get("argv", [])]
        if not argv or argv[0] in ("stats", "dev"):  # reading a report is not a query
            continue
        calls.append({"ts": row.get("ts"), "session_id": row.get("session_id"),
                      "command": argv[0], "query": " ".join(a for a in argv[1:] if not a.startswith("-")),
                      "exit": row.get("exit"), "ms": row.get("ms"),
                      "output_bytes": row.get("output_bytes"), "results": row.get("results"),
                      "flags": row.get("flags") or []})
    return calls


def first_call(store: StorePaths, rec: SessionRecord) -> tuple[str | None, str | None]:
    """(kind, `ctx` subcommand) of the session's first search, read or `ctx` call; the subcommand
    is set only for a `ctx` call. (None, None) without a readable transcript."""
    for turn in transcript_turns(store, rec):
        for item in turn.items:
            if item.kind != "tool_call" or item.name is None:
                continue
            command = item.text.split("command=", 1)[1] if item.name == "Bash" \
                and "command=" in item.text else None
            kind = tool_kind(item.name, command)
            if kind == "ctx":
                return kind, ctx_invocations(command)[0][0]
            if kind in {"search", "read"}:
                return kind, None
    return None, None


def first_tool(store: StorePaths, rec: SessionRecord) -> str | None:
    """The kind of the session's first search, read or `ctx` call; None without a readable transcript."""
    return first_call(store, rec)[0]


def ctx_first(store: StorePaths, sessions: list[SessionRecord]) -> dict:
    firsts = {r.session_id: first_call(store, r) for r in sessions}
    considered = [k for k, _ in firsts.values() if k is not None]
    first = sum(k == "ctx" for k in considered)
    graph_first = sum(sub in {"map", "code", "impact"} for _, sub in firsts.values())
    return {"sessions_considered": len(considered), "ctx_first": first,
            "ctx_first_share": first / len(considered) if considered else None,
            "graph_first": graph_first,
            "graph_first_share": graph_first / len(considered) if considered else None,
            "first_tool": {sid: k for sid, (k, _) in firsts.items()}}


def adoption(sessions: list[SessionRecord]) -> dict:
    """Sessions that called `ctx` at all and `ctx find`, overall and by week of the start."""
    def row(group: list[SessionRecord]) -> dict:
        return {"sessions": len(group), "with_ctx": sum(bool(sum(r.ctx_calls.values())) for r in group),
                "with_find": sum(bool(r.ctx_calls.get("find")) for r in group)}

    weeks: dict[str, list[SessionRecord]] = {}
    for rec in sessions:
        if week := week_of(rec.started_at):
            weeks.setdefault(week, []).append(rec)
    total = row(sessions)
    graph = {"with_map": sum(bool(r.ctx_calls.get("map")) for r in sessions),
             "with_code": sum(bool(r.ctx_calls.get("code")) for r in sessions),
             "with_impact": sum(bool(r.ctx_calls.get("impact")) for r in sessions),
             "with_why_name": sum(bool(r.ctx_calls.get("why#name")) for r in sessions)}
    return {**total, **graph,
            **{f"{k}_share": v / len(sessions) if sessions else None for k, v in graph.items()}, "with_ctx_share": total["with_ctx"] / len(sessions) if sessions else None,
            "with_find_share": total["with_find"] / len(sessions) if sessions else None,
            "by_week": [{"week": w, **row(weeks[w])} for w in sorted(weeks)]}


def prompt_follow_through(sessions: list[SessionRecord]) -> dict:
    """Of the sessions given a prompt brief, those that then ran `ctx show` or `ctx find`.

    The prompt brief comes on the first prompt, so any such call in the session is after it. The
    record's own `ctx_calls` decide: they cover every session, where the call log is windowed,
    rotated and joined by a time guess.
    """
    given = [r for r in sessions if r.prompt_brief_tokens]
    followed = sum(bool(r.ctx_calls.get("show") or r.ctx_calls.get("find")) for r in given)
    return {"sessions_given": len(given), "followed": followed,
            "share": followed / len(given) if given else None}


def summarize(calls: list[dict], first: dict, adopted: dict, prompt_brief: dict) -> dict:
    by_command: dict[str, int] = {}
    flags: dict[str, int] = {}
    for c in calls:
        by_command[c["command"]] = by_command.get(c["command"], 0) + 1
        for f in c["flags"]:
            flags[f] = flags.get(f, 0) + 1
    times = [c["ms"] for c in calls if isinstance(c["ms"], (int, float))]
    sizes = [c["output_bytes"] for c in calls if isinstance(c["output_bytes"], int)]
    counts = [c["results"] for c in calls if isinstance(c["results"], int)]
    return {"calls": len(calls), "from_sessions": sum(c["session_id"] is not None for c in calls),
            "failed": sum(bool(c["exit"]) for c in calls), "by_command": by_command,
            "ms_p50": percentile(times, 50), "ms_p95": percentile(times, 95),
            "output_bytes_total": sum(sizes), "results_total": sum(counts), "flags": flags,
            "sessions_considered": first["sessions_considered"],
            "ctx_first": first["ctx_first"], "ctx_first_share": first["ctx_first_share"],
            "graph_first": first["graph_first"], "graph_first_share": first["graph_first_share"],
            "adoption": adopted, "prompt_brief": prompt_brief}
