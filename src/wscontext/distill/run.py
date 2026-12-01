"""One distillation run: headless Claude Code over one source, then the run and its events.

Every call runs `claude -p` with hooks off, no session persistence and no tools, from a
temporary working folder, with the input on stdin (build plan D7). A failed call writes no
record; every run, failed or not, is one line of `logs/distill.jsonl`.
"""

import json
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from wscontext.capture.state import git_author, read_json, update_json
from wscontext.config import Config
from wscontext.distill import prompt, spend
from wscontext.distill.sources import (Source, document_origin, file_sections, section_source,
                                      session_source)
from wscontext.gitutil import GitError
from wscontext.history.branch import commit_paths
from wscontext.logs import now_iso
from wscontext.store import notices
from wscontext.store.decisions import (Decision, DecisionEvent, DecisionRun, current,
                                       new_event_id, new_run_id, write_event, write_run)
from wscontext.store.paths import StorePaths
from wscontext.store.records import RecordError, read_session

MAX_TURNS = 3
MISSING_NOTICE = "distill-failed"
MAX_FAILURES = 3


def failures_path(store: StorePaths) -> Path:
    """Failed runs that spent usage, per source; the worker stops retrying one at MAX_FAILURES."""
    return store.state / "distill-failures.json"


class ClaudeMissing(Exception):
    """`claude` is not on PATH, so no source can be distilled."""


class _Failed(Exception):
    pass


def claude_argv(claude: str, config: Config) -> list[str]:
    return [claude, "-p", "--output-format", "json",
            "--json-schema", json.dumps(prompt.SCHEMA, separators=(",", ":")),
            "--model", config.distill.model,
            "--tools", "", "--disallowedTools", "mcp__*",
            "--max-turns", str(MAX_TURNS), "--no-session-persistence",
            "--settings", json.dumps({"disableAllHooks": True}),
            "--max-budget-usd", str(config.distill.max_item_usd)]


def _source_input(store: StorePaths, config: Config, source: Source
                  ) -> tuple[prompt.Input, str, str]:
    """(input, source date, author). Raises LookupError when the source is gone."""
    if source.kind == "session":
        try:
            record = read_session(store, source.id)
        except (OSError, RecordError):
            raise LookupError("no session record") from None
        found = session_source(store, config, record, source.automatic)
        if found is None:
            raise LookupError("no stored copy of the session")
        return found[1], record.ended_at or record.started_at or "", record.author
    for sec in file_sections(store, source.path):
        if sec.key == source.id:
            date, author = document_origin(store, source.path)
            return section_source(config, sec, date)[1], date, author
    raise LookupError("document section not found")


def _call(claude: str, config: Config, stdin: str, entry: dict) -> dict:
    """The structured output of one `claude` call; usage and cost go on `entry`."""
    with tempfile.TemporaryDirectory(prefix="wscontext-distill-") as tmp:
        try:
            proc = subprocess.run(claude_argv(claude, config), input=stdin, cwd=tmp,
                                  capture_output=True, text=True, encoding="utf-8",
                                  errors="replace", timeout=config.distill.timeout_s)
        except subprocess.TimeoutExpired:
            entry["timed_out"] = True
            raise _Failed(f"timed out after {config.distill.timeout_s} s") from None
    try:
        out = json.loads(proc.stdout)
    except ValueError:
        out = None
    if isinstance(out, dict):
        if isinstance(out.get("usage"), dict):
            entry["usage"] = out["usage"]
        if isinstance(out.get("total_cost_usd"), (int, float)):
            entry["cost_usd"] = out["total_cost_usd"]
    if proc.returncode != 0:
        detail = (proc.stderr.strip() or proc.stdout.strip()).splitlines()[:1]
        raise _Failed(f"claude exited {proc.returncode}" + (f": {detail[0]}" if detail else ""))
    if not isinstance(out, dict):
        raise _Failed("claude printed no JSON object")
    if out.get("is_error"):
        raise _Failed(f"claude reported an error: {out.get('subtype')}: "
                      f"{str(out.get('result', ''))[:200]}")
    structured = out.get("structured_output")
    if not isinstance(structured, dict) or not isinstance(structured.get("decisions"), list):
        raise _Failed("no structured_output")
    return structured


def _strings(value) -> list[str]:
    return [s.strip() for s in value if isinstance(s, str) and s.strip()] \
        if isinstance(value, list) else []


def _records(structured: dict, run_id: str, source: Source, inp: prompt.Input, date: str,
             author: str, offered: set[str]) -> tuple[list[Decision], list[tuple[str, str | None]]]:
    """The answer checked again: decisions, and (record, replaced by) supersessions. A
    `replaces` ID that was not offered is dropped; an old record is replaced once."""
    decisions: list[Decision] = []
    supersede: list[tuple[str, str | None]] = []
    replaced: set[str] = set()
    for item in structured["decisions"]:
        text = item.get("decision") if isinstance(item, dict) else None
        if not isinstance(text, str) or not text.strip():
            continue
        exchange = item.get("exchange")
        if type(exchange) is not int or exchange not in inp.exchanges:
            exchange = None
        why = item.get("why")
        d = Decision(id=f"{run_id}-{len(decisions) + 1}", text=text.strip(),
                     why=why.strip() if isinstance(why, str) else "",
                     rejected=_strings(item.get("rejected")), files=_strings(item.get("files")),
                     names=_strings(item.get("names")), source_kind=source.kind,
                     source=source.id, exchange=exchange, source_date=date, author=author)
        decisions.append(d)
        for old in _strings(item.get("replaces")):
            if old in offered and old not in replaced:
                replaced.add(old)
                supersede.append((old, d.id))
        if item.get("superseded_in_source") is True:
            supersede.append((d.id, None))
    return decisions, supersede


def _write(store: StorePaths, config: Config, run: DecisionRun,
           supersede: list[tuple[str, str | None]], entry: dict) -> DecisionRun | None:
    """Write the run and one event per supersession, then commit them to the history ref.
    Returns the run, or None when it could not be written."""
    try:
        paths = [write_run(store, run, config)]
        who = git_author(store)
        for old, new in supersede:
            paths.append(write_event(store, DecisionEvent(
                event=new_event_id(), kind="supersede", record=old, by=new,
                origin="machine-written", at=now_iso(), author=who), config))
    except (OSError, RecordError) as e:
        entry["error"] = f"write: {type(e).__name__}: {e}"
        return None
    entry.update(ok=True, records=len(run.decisions), superseded=len(supersede))
    try:
        commit_paths(store, paths, f"wscontext: decisions {run.source}")
    except (GitError, OSError, ValueError) as e:
        entry.update(ok=False, error=f"commit: {e}")
    return run


def distill(store: StorePaths, config: Config, source: Source) -> DecisionRun | None:
    """Distill one source. Returns the run written, or None when nothing was written.
    Raises ClaudeMissing, after logging it and posting a notice, when `claude` is not on PATH."""
    started = time.monotonic()
    run_id = new_run_id()
    entry: dict = {"ts": now_iso(), "kind": source.kind, "source": source.id, "run": run_id,
                   "model": config.distill.model, "input_chars": 0, "records": 0, "ok": False}

    def done(run: DecisionRun | None) -> DecisionRun | None:
        entry["ms"] = round((time.monotonic() - started) * 1000)
        spend.log_run(store, config, entry)
        # a failure that spent usage counts against automatic retries; a success clears them
        path = failures_path(store)
        if run is None and (entry.get("cost_usd", 0) > 0 or entry.get("timed_out")):
            update_json(path, lambda d: d.update({source.id: int(d.get(source.id, 0)) + 1}),
                        config)
        elif run is not None and source.id in read_json(path):
            update_json(path, lambda d: d.pop(source.id, None), config)
        return run

    try:
        inp, date, author = _source_input(store, config, source)
    except LookupError as e:
        entry["error"] = str(e)
        return done(None)
    entry["input_chars"] = len(inp.text)
    if not inp.text.strip():
        # nothing to read: an empty run marks the source distilled without a call
        run = DecisionRun(run=run_id, source=source.id, source_kind=source.kind,
                          input_hash=inp.hash, created_at=now_iso())
        return done(_write(store, config, run, [], entry))
    claude = shutil.which("claude")
    if claude is None:
        entry["error"] = spend.CLAUDE_MISSING_ERROR
        done(None)
        notices.post(store, config, MISSING_NOTICE,
                     "wscontext: distillation is on, but the `claude` command is not on PATH, "
                     "so nothing was distilled. Install Claude Code, or set "
                     "`[distill] enabled = false` in .wscontext/config.toml.")
        raise ClaudeMissing()
    offered = prompt.candidates(current(store), source.id, inp)
    stdin = prompt.build(config, source.kind, inp, offered, prompt.rejected_texts(store, source.id))
    try:
        structured = _call(claude, config, stdin, entry)
    except (_Failed, OSError) as e:
        entry["error"] = str(e)
        return done(None)
    decisions, supersede = _records(structured, run_id, source, inp, date, author,
                                    {c.decision.id for c in offered})
    run = DecisionRun(run=run_id, source=source.id, source_kind=source.kind,
                      model=config.distill.model, input_hash=inp.hash,
                      usage=entry.get("usage", {}), cost_usd=entry.get("cost_usd"),
                      created_at=now_iso(), decisions=decisions)
    return done(_write(store, config, run, supersede, entry))
