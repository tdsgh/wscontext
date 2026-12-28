"""Terminal tables for the stats views. Each section is one block; `--json` carries the same numbers."""

from wscontext.cli.output import Block


def table(headers: list[str], rows: list[list]) -> list[str]:
    cells = [headers, *([("-" if c is None else str(c)) for c in row] for row in rows)]
    widths = [max(len(r[i]) for r in cells) for i in range(len(headers))]
    return [("  ".join(c.ljust(w) for c, w in zip(r, widths))).rstrip() for r in cells]


def share(value: float | None) -> str:
    return "n/a" if value is None else f"{value * 100:.0f}%"


def size(n: int | None) -> str:
    if n is None:
        return "-"
    for unit in ("B", "KB", "MB"):
        if n < 1024:
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


def seconds(value: float | None) -> str:
    return "-" if value is None else f"{value:.0f}s" if value >= 10 else f"{value:.1f}s"


def ms(value: float | None) -> str:
    return "-" if value is None else f"{value:.0f} ms"


def counts(d: dict[str, int]) -> str:
    return ", ".join(f"{k} {n}" for k, n in sorted(d.items())) or "none"


def _block(view: str, title: str, body: list[str], data: dict) -> Block:
    return Block("stats", view, title, None, body, [], data)


def _named(items: list[dict]) -> str:
    return ", ".join(f"{i['name']} {size(i['bytes'])}" for i in items) or "none"


def _groups(d: dict[str, int]) -> str:
    ranked = sorted(d.items(), key=lambda kv: (-kv[1], kv[0]))
    return ", ".join(f"{k} {size(n)}" for k, n in ranked) or "empty"


def _snapshots(figures: dict) -> str:
    snap = figures["snapshots"]
    return f"PreCompact snapshots {size(snap['bytes'])} in {snap['files']} files"


def _warning_line(w: dict) -> str:
    what = f"session {w['id']}" if w["scope"] == "session" else w["scope"]
    line = f"{what}: {size(w['bytes'])} is over the {size(w['limit'])} limit; largest: {_named(w['largest'])}"
    if w.get("largest_kinds"):
        line += f"; by kind: {_named(w['largest_kinds'])}"
    if w.get("largest_sessions"):
        line += f"; by session: {_named(w['largest_sessions'])}"
    return line


def unknown_line(u: dict) -> str:
    """The warning about what `recent_unknown` found, in one line."""
    kinds = ", ".join(f"{name} ({row['count']})" for name, row in
                      sorted(u["kinds"].items(), key=lambda kv: (-kv[1]["bytes"], kv[0])))
    part = f"{u['share']:.1%}" if u["share"] >= 0.001 else "under 0.1%"
    writer = f"Claude Code {u['version']}" if u["version"] else "an unnamed Claude Code version"
    return (f"unknown transcript entries: {kinds}; {part} of the recent transcripts, "
            f"written by {writer}")


def data_blocks(d: dict) -> list[Block]:
    s = d["sync"]
    if s["sharing"]:
        behind = "unknown" if s["behind"] is None else f"{s['ahead']} ahead, {s['behind']} behind"
        sharing = f"on, remote {s['remote']}: {behind}; {s['pending_sessions']} sessions pending"
    else:
        sharing = "off (no sync remote set)"
    imported = f" ({d['imported_sessions']} imported)" if d["imported_sessions"] else ""
    body = [f"sessions: {d['sessions']}{imported}; turns: {d['turns']}; transcript events: {d['transcript_events']}",
            f"commits: {d['commits']}; linked to a session: {d['linked']} ({share(d['linked_share'])})",
            f"store: {size(d['store_bytes'])}; history branch: {size(d['branch_bytes'])}",
            f"redaction hits: {d['redaction_hits']} across {d['transcript_copies']} transcript copies",
            f"sharing: {sharing}"]
    if d["unknown_entries"]:
        body.append(f"WARNING {unknown_line(d['unknown_entries'])}: update wscontext")
    t, r, ix = d["transcript"], d["retrieval"], d["index"]
    ratio = (f"; {share(t['stored_of_known_source'] / t['source'])} of the source Claude Code wrote "
             f"({size(t['source'])}, {t['sessions_with_source']} sessions with a source)"
             if t["source"] else "; source transcripts not available for comparison")
    volume = [f"stored transcripts: {size(t['stored'])}{ratio}",
              f"by kind: {_groups(t['kinds'])}",
              f"local store: {size(d['local']['bytes'])} ({_groups(d['local']['groups'])}); "
              f"{_snapshots(d['local'])}; {d['pruned_paths']} raw files pruned",
              f"history branch: {size(d['history_branch']['bytes'])} ({_groups(d['history_branch']['groups'])}); "
              f"{_snapshots(d['history_branch'])}",
              f"shared history: {size(d['shared_history']['bytes'])} ({_groups(d['shared_history']['groups'])}); "
              f"{_snapshots(d['shared_history'])}",
              f"limits: {size(d['limits']['session_warn_bytes'])} per session, "
              f"{size(d['limits']['store_warn_bytes'])} per store"]
    if t["sessions_measured"]:
        volume.append(f"{t['sessions_measured']} sessions captured before schema 2 were measured on their stored copy")
    volume += [f"WARNING {_warning_line(w)}" for w in d["warnings"]] or ["size warnings: none"]
    per_session = table(["session", "stored", "snapshots", "source", "largest kind"],
                        [[v["session_id"], size(v["stored"]), size(v["snapshot_bytes"]), size(v["source"]),
                          _named(_top_kinds(v["kinds"]))] for v in d["per_session"]]) \
        if d["per_session"] else ["no sessions"]
    growth = [[g["week"], size(g["bytes"]), ("+" if g["growth"] >= 0 else "-") + size(abs(g["growth"]))]
              for g in d["growth"]["history_branch"]]
    new_sessions = [[g["week"], g["sessions"], size(g["stored_bytes"])] for g in d["growth"]["sessions"]]
    growth_body = [*(table(["week", "history branch", "growth"], growth) if growth else ["no history commits"]),
                   *(table(["week", "sessions started", "stored"], new_sessions) if new_sessions else [])]
    index = ([f"size: {size(ix['bytes'])}; sessions: {ix['sessions']}; commits: {ix['commits']}; "
              f"lag: {ix['lag']} sources behind captured history"]
             if ix["present"] else ["no index on this machine yet"])
    brief = [f"prompt brief: {'on' if r['prompt_brief'] else 'off'}; sessions given one: "
             f"{r['sessions_with_prompt_brief']} ({share(r['prompt_brief_share'])} of sessions); "
             f"prompt brief tokens given: {r['prompt_brief_tokens']}"]
    summary = {k: v for k, v in d.items() if k not in ("per_session", "growth")}
    return [_block("data", "collected data", body, summary),
            _block("data-volume", "stored volume", volume, {k: d[k] for k in (
                "transcript", "local", "history_branch", "shared_history", "pruned_paths", "limits",
                "warnings")}),
            _block("data-sessions", "largest stored sessions", per_session,
                   {"per_session": d["per_session"]}),
            _block("data-growth", "growth per week", growth_body, {"growth": d["growth"]}),
            _block("data-index", "index", index, {"index": ix}),
            _block("data-brief", "prompt brief", brief, {"retrieval": r})]


def _top_kinds(kinds: dict[str, int]) -> list[dict]:
    ranked = sorted(kinds.items(), key=lambda kv: (-kv[1], kv[0]))[:3]
    return [{"name": k, "bytes": n} for k, n in ranked if n]


def turns_blocks(t: dict) -> list[Block]:
    body = [f"sessions: {t['sessions']}; turns: {t['turns']}",
            f"turn duration: p50 {seconds(t['turn_seconds_p50'])}, p95 {seconds(t['turn_seconds_p95'])}"
            f" ({t['timed_turns']} timed)",
            f"tool calls: {counts(t['tool_calls'])}",
            "tokens: " + (counts(t["tokens"]) if t["tokens"] else "not exposed by the transcript")]
    rows = [[r["session_id"], (r["started_at"] or "")[:10], r["turns"], seconds(r["seconds"]),
             counts(r["tool_calls"])] for r in t["per_session"]]
    sessions = _block("turns-sessions", "per session",
                      table(["session", "date", "turns", "time", "tools"], rows) if rows else
                      ["no sessions"], {"per_session": t["per_session"]})
    summary = {k: v for k, v in t.items() if k != "per_session"}
    return [_block("turns", "turns over the window", body, summary), sessions]


def queries_blocks(q: dict, calls: list[dict], shown: int) -> list[Block]:
    body = [f"calls: {q['calls']} ({q['from_sessions']} from sessions, {q['failed']} failed); "
            f"by command: {counts(q['by_command'])}",
            f"latency: p50 {ms(q['ms_p50'])}, p95 {ms(q['ms_p95'])}; "
            f"answers: {size(q['output_bytes_total'])}; results returned: {q['results_total']}",
            f"freshness flags: {counts(q['flags'])}",
            f"ctx before first search or read: {q['ctx_first']} of {q['sessions_considered']} "
            f"sessions ({share(q['ctx_first_share'])})"]
    a = q["adoption"]
    body += [f"sessions that called ctx: {a['with_ctx']} of {a['sessions']} ({share(a['with_ctx_share'])}); "
             f"called ctx find: {a['with_find']} ({share(a['with_find_share'])})"]
    body += [f"sessions with ctx map: {a['with_map']} ({share(a['with_map_share'])}); "
             f"with ctx why on a name: {a['with_why_name']} ({share(a['with_why_name_share'])})",
             f"sessions with the removed commands: code {a['with_code']} "
             f"({share(a['with_code_share'])}); impact {a['with_impact']} "
             f"({share(a['with_impact_share'])})",
             f"a graph command (map, code or impact) before any other search, read or ctx call: "
             f"{q['graph_first']} of {q['sessions_considered']} sessions "
             f"({share(q['graph_first_share'])})"]
    p = q["prompt_brief"]
    body += [f"sessions given a prompt brief that then ran ctx show or ctx find: {p['followed']} of "
             f"{p['sessions_given']} ({share(p['share'])})"]
    weekly = [[w["week"], w["sessions"], w["with_ctx"], w["with_find"]] for w in a["by_week"]]
    if weekly:
        body += table(["week", "sessions", "ctx", "find"], weekly)
    rows = [[(c["ts"] or "")[:19], c["session_id"] or "-", c["command"], c["query"][:40],
             c["results"], size(c["output_bytes"]), ms(c["ms"]), ",".join(c["flags"]) or "-"]
            for c in calls[-shown:]] if shown else []
    listing = _block("queries-calls", f"last {len(rows)} of {len(calls)} calls",
                     table(["time", "session", "cmd", "query", "results", "size", "latency",
                            "flags"], rows) if rows else ["no calls"], {"calls": calls})
    return [_block("queries", "ctx calls", body, q), listing]


def hooks_blocks(h: dict) -> list[Block]:
    rows = [[e["event"], e["runs"], e["failures"], ms(e["p50_ms"]), ms(e["p95_ms"])]
            for e in h["events"]]
    body = [f"runs: {h['runs']}; failures: {h['failures']}",
            *(table(["event", "runs", "failed", "p50", "p95"], rows) if rows else ["no runs logged"])]
    blocks = [_block("hooks", "capture health", body, {k: v for k, v in h.items()
                                                      if k != "recent_failures"})]
    if h["recent_failures"]:
        lines = [f"{f['ts']} {f['event']} {f['session_id'] or '-'}: {f['error']}"
                 for f in h["recent_failures"]]
        blocks.append(_block("hooks-failures", "recent failures", lines,
                             {"recent_failures": h["recent_failures"]}))
    return blocks


def session_blocks(d: dict, calls: list[dict], first: str | None, volume: dict) -> list[Block]:
    body = [f"{d['branch'] or 'unknown branch'} by {d['author']}; "
            f"started {d['started_at'] or '-'}; ended {d['ended_at'] or 'not recorded'}",
            *([f"imported on {d['imported_at'][:10]}: no hook-side figures"] if d["imported_at"] else []),
            f"turns: {len(d['turns'])}; tool calls: {counts(d['tool_calls'])}",
            f"ctx calls: {counts(d['ctx_calls'])}",
            "tokens: " + (counts(d["tokens"]) if d["tokens"] else "not exposed by the transcript"),
            f"first search, read or ctx call: {first or 'none or transcript unavailable'}",
            f"ended by: {d['ended_by'] or 'not recorded'}"
            + (f"; retrieval (a switch before 0.8.0): {'on' if d['retrieval'] else 'off'}"
               if d["retrieval"] is not None else "")
            + (f"; session-start brief (before 0.8.0): {d['brief_tokens']} tokens" if d["brief_tokens"] else ""),
            "prompt brief: " + ("not recorded" if d["prompt_brief_tokens"] is None else "none given"
                                if not d["prompt_brief_tokens"] else f"{d['prompt_brief_tokens']} tokens, named "
                                + (", ".join(d["prompt_brief_sessions"] or []) or "no sessions")),
            f"stored: {size(volume['stored'])} (source {size(volume['source'])}"
            f"{'; measured on the stored copy' if volume['measured'] else ''}); "
            f"by kind: {_groups(volume['kinds'])}; PreCompact snapshots: {size(volume['snapshot_bytes'])}"]
    rows = [[t["index"], (t["started_at"] or "")[:19], seconds(t["seconds"]),
             counts(t["tool_calls"])] for t in d["turns"]]
    turns = _block("session-turns", "turns",
                   table(["turn", "started", "time", "tools"], rows) if rows else ["no turns"],
                   {"turns": d["turns"]})
    call_rows = [[(c["ts"] or "")[:19], c["command"], c["query"][:40], c["results"],
                  size(c["output_bytes"]), ms(c["ms"]), ",".join(c["flags"]) or "-"] for c in calls]
    queries = _block("session-calls", "ctx calls",
                     table(["time", "cmd", "query", "results", "size", "latency", "flags"],
                           call_rows) if call_rows else ["no ctx calls joined to this session"],
                     {"calls": calls})
    summary = {k: v for k, v in d.items() if k != "turns"}
    return [_block(d["session_id"], "session statistics", body, {**summary, "first_tool": first, "volume": volume}),
            turns, queries]


def _known(value: object, unit: str = "") -> str:
    return "unknown" if value is None else f"{value}{unit}"


def _total(s: dict, of: str = "plan") -> str:
    """A sum, with how many it leaves out because they cannot be told."""
    if s["total"] is None or not s["unknown"]:
        return _known(s["total"])
    return f"{s['total']} (unknown for {s['unknown']} {of}{'s' * (s['unknown'] != 1)})"


def _tokens(tokens: dict[str, int] | None) -> str:
    return f"{sum(tokens.values()):,} tokens ({counts(tokens)})" if tokens else "tokens unknown"


def _check_line(c: dict | None) -> str:
    if c is None or c["status"] is None:
        return "unknown"
    return c["status"] + (f" ({c['found']})" if c["found"] else "") + (f": {c['reason']}" if c["reason"] else "")


def _plan_block(p: dict) -> Block:
    commands = [f"{s['command']} {(s['at'] or 'at an unknown time')[:16]}: `{s['show']}`" for s in p["sessions"]]
    if p["kit"] == "older":
        body = ["claude-kit before its checks: nothing can be told", *commands]
        return Block("plan", p["plan"] or "unknown", p["title"] or "", (p["last_used"] or "")[:10] or None,
                     [f"repository: {p['repository']}", *body], [], p)
    where = {"file": f"file {p['text_at']}", "git": f"`git show {p['text_at']}`",
             "session": "the sessions below"}.get(p["text_from"], "not found")
    kit = {"stage 10": "with the checks of stage 10", "moments": "with moments"}.get(p["kit"], "unknown")
    body = [f"repository: {p['repository']}; text: {where}",
            f"wscontext: {', '.join(p['versions'] or ['unknown'])}; "
            f"kit: {kit}",
            "moments: " + "; ".join(f"{m} {_known(s)}" for m, s in p["moments"].items())]
    if any(p["checks"].values()):
        body.append("checks: " + "; ".join(f"{n} {_check_line(c)}" for n, c in p["checks"].items() if c))
    if missed := [f"{m} in {s['session_id']}" for s in p["sessions"] for m in s["not_used"]]:
        body.append(f"not used: {', '.join(missed)}")
    readable = None if p["entries"] is None else len(p["entries"])
    body.append(f"entries: {_known(readable)}"
                + (f"; the checks say {p['entries_said']}" if p["entries_said"] and p["entries_said"] > (readable or 0)
                   else ""))
    for e in p["entries"] or []:
        outcome = _known(e["outcome"]) + (f" ({e['answer']})" if e["answer"] else "")
        body.append(f"  {e['number']} {_known(e['kind'])}, for {_known(e['for'])}, {outcome}: {e['title']}"
                    f" -> {'`' + e['command'] + '`' if e['command'] else 'source unknown'}")
    added, left = p["files"]["added"], p["files"]["not_affected"]
    body.append(f"suggested files: {_known(None if added is None else len(added))} added, "
                f"{_known(None if left is None else len(left))} not affected")
    body += [f"  added to {f['step'] or 'a step'}: {f['file']}" for f in added or []]
    body += [f"  not affected: {f['file']}" for f in left or []]
    d = p["documents"]
    body.append(f"documents: {_known(d['listed'])} listed"
                + (f" and {d['not_shown']} more not shown" if d["not_shown"] else "")
                + f", {_known(d['corrected'])} corrected"
                + (f" ({d['gone']} gone from the second list, {d['unclear']} cannot be told)" if d["unclear"] else ""))
    for r in p["runs"] or []:
        body.append(f"check at {r['moment']}: {seconds(r['seconds']) if r['seconds'] is not None else 'time unknown'}, "
                    f"{_tokens(r['tokens'])}; {_known(r['searches'])} searches, {_known(r['empty_searches'])} empty"
                    + (f" ({r['unclear_searches']} cannot be told)" if r["unclear_searches"] else "")
                    + f"; {_known(r['sessions_opened'])} sessions opened, {_known(r['whole_sessions_opened'])} whole"
                    + (f"; `ctx show {r['session_id']} --subagent {r['agent_id']}`" if r["agent_id"] else ""))
    if not p["runs"]:
        body.append("time and tokens of the checks: unknown")
    return Block("plan", p["plan"] or "unknown", p["title"] or "", (p["last_used"] or "")[:10] or None,
                 [*body, *commands], [], p)


def plans_blocks(report: dict) -> list[Block]:
    s = report["summary"]
    e, f, d, r = s["entries"], s["files"], s["documents"], s["runs"]
    body = [f"repositories: {', '.join(report['repositories']) or 'none'}",
            *(f"not read: {x['path']}: {x['reason']}" for x in report["skipped"]),
            f"plans: {s['plans']}",
            *(f"{m}: {counts(n)}" for m, n in s["moments"].items()),
            f"entries: {_total(e)}" + (f"; {e['unreadable']} more cannot be read" if e["unreadable"] else ""),
            *(f"  by {name}: {'unknown' if of is None else counts(of)}"
              for name, of in (("kind", e["kinds"]), ("outcome", e["outcomes"]))),
            f"suggested files: added {_total(f['added'])}; not affected {_total(f['not_affected'])}",
            f"documents: listed {_total(d['listed'])}; corrected {_total(d['corrected'])}",
            f"checks in an agent: {_known(r['agents'])}; searches {_total(r['searches'], 'check')}, "
            f"empty {_total(r['empty_searches'], 'check')}; sessions opened "
            f"{_total(r['sessions_opened'], 'check')}, whole {_total(r['whole_sessions_opened'], 'check')}",
            f"  time {seconds(r['seconds']['total']) if r['seconds']['total'] is not None else 'unknown'}"
            f"; {_tokens(r['tokens'])}"
            + (f"; tokens unknown for {r['tokens_unknown']} checks" if r["tokens"] and r["tokens_unknown"] else "")]
    summary = {k: v for k, v in report.items() if k != "plans"}
    return [_block("plans", "build plans of claude-kit", body, summary), *map(_plan_block, report["plans"])]
