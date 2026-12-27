"""Cut a benchmark subject from a repository: a bundle at one commit and the store as it stood then.

    .venv/bin/python acceptance/snapshot_subject.py REPO --commit SHA
        (--before-session ID | --at TIME) --out DIR [--branch master] [--deselect NODE ...]

Writes, into a new or empty DIR:

- `repo.bundle`: the branch at SHA, with no other ref.
- `store/`: the session records and raw files (transcript copies, PreCompact snapshots, subagent
  files) of every session that started before session ID started and has no stored entry, its own
  or a subagent's, at or after that moment, and the checkpoint records whose commit is reachable
  from SHA. Copied as stored; they passed the redactor when captured. A kept checkpoint names only
  kept sessions; one left with none is left out. A session that started before the cut and has an
  entry at or after it stops the snapshot with an error naming it. `ended_at` plays no part.
  With `--at TIME` a session that spans the cut is cut inside, see below.
- `subject.toml`, for `benchmark.py --subject DIR`. Its suite leaves out each `--deselect` test.

`--at TIME` (ISO, with a time zone) keeps every session that started before TIME, as the store could
have held it at that moment:

- A session with nothing at or after TIME is copied as stored.
- Of any other, each transcript ends before its first line at or after TIME, and a subagent file that
  starts later goes. Lines without a time go with the line before them. The record is made again
  from what is left, as `ctx import` makes one, so a session that only closed after TIME gets a new
  record too. One without a transcript line before TIME is left out.
- A PreCompact snapshot is kept when it was made before TIME, a checkpoint when it was written before.
- File times at or after TIME are set to one second before it.

At the end every kept file is read again. A time at or after TIME stops the script and removes DIR.
A commit in the bundle that is dated at or after TIME is only reported: `--commit` decides that.

Only reads REPO and its store. Prints the session and checkpoint counts kept and left out. Not part
of the offline suite (pytest never collects `acceptance/`).
"""

import argparse
import json
import os
import re
import shlex
import shutil
import sys
import tempfile
from collections.abc import Iterator
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

from record_corpus import RAW_NAME
from recover_checkpoints import transcripts
from wscontext.adapters.claude_code import ClaudeCodeAdapter
from wscontext.adapters.claude_home import Transcript, _read_head
from wscontext.capture import importer
from wscontext.capture.worker import stored_sizes
from wscontext.config import Config, load_config
from wscontext.gitutil import GitError, git
from wscontext.redact.account import with_account_ids
from wscontext.store.paths import StorePaths
from wscontext.store.records import read_session, write_session

SUBJECT_TOML = """\
bundle = "repo.bundle"
branch = "{branch}"
store = "store"
suite = {suite}
setup = "uv-venv"
tools = "Bash(.venv/bin/pytest:*)"
"""

STAMP = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d(:\d\d(\.\d+)?)?(Z|[+-]\d\d:\d\d)")


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def when(stamp: str) -> datetime:
    return datetime.fromisoformat(stamp.replace("Z", "+00:00"))


def last_entries(store: StorePaths) -> dict[str, datetime]:
    """Session ID -> its latest stored entry, from its own transcript and its subagents', read through the adapter."""
    adapter, last = ClaudeCodeAdapter(), {}
    for sid, path, sidechain in transcripts(store):
        parsed = adapter.parse(path, sidechain=sidechain)
        if not parsed.supported:
            sys.exit(f"{path}: a transcript the adapter does not support, so its last entry is unknown")
        for e in parsed.events:
            if e.timestamp:
                last[sid] = max(last.get(sid, when(e.timestamp)), when(e.timestamp))
    return last


def started_before(store: StorePaths, prefix: str) -> tuple[set[str], set[str]]:
    """(session IDs that started before session `prefix` and have no stored entry at or after that
    moment, the other session IDs). A session that spans the cut stops the snapshot."""
    records = {p.stem: read_json(p) for p in sorted((store.records / "sessions").glob("*.json"))}
    cut = [sid for sid in records if sid.startswith(prefix)]
    if len(cut) != 1:
        sys.exit(f"--before-session {prefix}: {len(cut)} stored sessions match, wanted 1")
    if not records[cut[0]].get("started_at"):
        sys.exit(f"session {cut[0]} has no start time")
    start = when(records[cut[0]]["started_at"])
    earlier = {sid for sid, r in records.items() if sid != cut[0] and r.get("started_at") and when(r["started_at"]) < start}
    last = last_entries(store)
    spanning = sorted(sid for sid in earlier if sid in last and last[sid] >= start)
    if spanning:
        sys.exit(f"session(s) {', '.join(spanning)} started before {cut[0]} and have an entry at or after its start "
                 f"({start.isoformat()}); the snapshot cannot cut between them")
    return earlier, set(records) - earlier


def record_times(value) -> Iterator[datetime]:
    """Every time a stored record holds, those of its turns included."""
    if isinstance(value, str) and STAMP.fullmatch(value):
        yield when(value)
    elif isinstance(value, (dict, list)):
        for v in value.values() if isinstance(value, dict) else value:
            yield from record_times(v)


def sessions_at(store: StorePaths, at: datetime) -> tuple[set[str], set[str], set[str]]:
    """(session IDs with nothing at or after `at`, those that started before it and have something
    later, the other session IDs)."""
    records = {p.stem: read_json(p) for p in sorted((store.records / "sessions").glob("*.json"))}
    last = last_entries(store)
    earlier = {sid for sid, r in records.items() if r.get("started_at") and when(r["started_at"]) < at}
    spanning = {sid for sid in earlier
                if any(t >= at for t in record_times(records[sid])) or (sid in last and last[sid] >= at)}
    return earlier - spanning, spanning, set(records) - earlier


def lines_before(data: bytes, at: datetime) -> bytes:
    """The transcript as it stood just before `at`: Claude Code only appends, so all from the first
    line at or after it was written later. Empty when no line has a time before `at`."""
    kept, timed = [], False
    for line in data.splitlines(keepends=True):
        try:
            entry = json.loads(line)
        except ValueError:
            entry = None
        stamp = entry.get("timestamp") if isinstance(entry, dict) else None
        if isinstance(stamp, str) and stamp:
            if when(stamp) >= at:
                break
            timed = True
        kept.append(line)
    return b"".join(kept) if timed else b""


def cut_session(out: StorePaths, sid: str, at: datetime, config: Config) -> bool:
    """Cuts one session of the copy `out` at `at` and makes its record again. False when nothing of
    its transcript is left; its files are then removed."""
    record_path = out.records / "sessions" / f"{sid}.json"
    main = next((p for p in sorted((out.raw / "sessions").glob("*.jsonl"))
                 if (m := RAW_NAME.fullmatch(p.name)) and m["sid"] == sid and not m["pc"]), None)
    folder = out.raw / "subagents" / sid
    agents, gone = [], set()
    for path in [*([main] if main else []), *sorted(folder.glob("*.jsonl"))]:
        data = lines_before(path.read_bytes(), at)
        if data:
            path.write_bytes(data)
        else:
            path.unlink()
        if path != main:
            agents.append(path) if data else gone.add(path.stem)
    adapter = ClaudeCodeAdapter()
    parsed = adapter.parse(main) if main and main.exists() else None
    if parsed is None or not parsed.supported:
        shutil.rmtree(folder, ignore_errors=True)
        for path in (out.raw / "sessions").glob("*.jsonl"):
            if (m := RAW_NAME.fullmatch(path.name)) and m["sid"] == sid:
                path.unlink()
        record_path.unlink()
        return False
    old = read_session(out, sid)
    uses = adapter.tool_uses(main) + [u for p in agents for u in adapter.tool_uses(p, sidechain=True)]
    worktree = old.worktree or str(out.root)
    source = Transcript(sid, main, (_read_head(main) or {}).get("cwd", worktree), old.branch, None, old.started_at, 0.0)
    new = importer._record(out, importer.OfferedSession(source, "", 0, None, worktree, old.started_at), parsed, uses)
    # what the session start wrote stays; only the later part could have changed the rest
    new = replace(new, author=old.author, agent=old.agent, head_start=old.head_start, started_at=old.started_at,
                  imported_at=old.imported_at if old.imported_at and when(old.imported_at) < at else None,
                  turns=[replace(t, author=old.author) for t in new.turns],
                  # an agent that still ran is not named in the main transcript yet
                  subagents=list(dict.fromkeys([*(a for a in new.subagents if a not in gone), *(p.stem for p in agents)])),
                  transcript_bytes=stored_sizes(main, folder))
    write_session(out, new, config)
    return True


def late_files(out: StorePaths, at: datetime) -> list[str]:
    """The kept files that hold a time at or after `at`, or a transcript whose times cannot be read."""
    adapter, late = ClaudeCodeAdapter(), []
    for path in sorted(out.raw.rglob("*.jsonl")):
        parsed = adapter.parse(path, sidechain=path.parent.parent == out.raw / "subagents")
        if not parsed.supported or any(e.timestamp and when(e.timestamp) >= at for e in parsed.events):
            late.append(path.name)
    return late + [p.name for p in sorted(out.records.rglob("*.json")) if any(t >= at for t in record_times(read_json(p)))]


def copy_sessions(store: StorePaths, kept: set[str], out: Path) -> int:
    """Copies the records and raw files of the kept sessions; returns the number of raw files."""
    files = 0
    for sid in sorted(kept):
        (out / "records" / "sessions").mkdir(parents=True, exist_ok=True)
        shutil.copy2(store.records / "sessions" / f"{sid}.json", out / "records" / "sessions" / f"{sid}.json")
    for path in sorted((store.raw / "sessions").glob("*.jsonl")):
        m = RAW_NAME.fullmatch(path.name)
        if m and m["sid"] in kept:
            (out / "raw" / "sessions").mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, out / "raw" / "sessions" / path.name)
            files += 1
    for folder in sorted((store.raw / "subagents").glob("*")):
        if folder.name in kept:
            shutil.copytree(folder, out / "raw" / "subagents" / folder.name)
            files += sum(1 for p in folder.rglob("*") if p.is_file())
    # the runner copies raw/ and records/ whole
    (out / "raw").mkdir(parents=True, exist_ok=True)
    (out / "records" / "sessions").mkdir(parents=True, exist_ok=True)
    return files


def copy_checkpoints(store: StorePaths, reachable: set[str], kept: set[str], out: Path,
                     at: datetime | None = None) -> tuple[int, int]:
    """Returns (checkpoints kept, checkpoints left out). With `at`, one written at or after it is left out."""
    (out / "records" / "checkpoints").mkdir(parents=True, exist_ok=True)
    taken = left = 0
    for path in sorted((store.records / "checkpoints").glob("*.json")):
        rec = read_json(path)
        ids = [s for s in rec["session_ids"] if s in kept]
        if rec["sha"] not in reachable or not ids or (at and rec.get("created_at") and when(rec["created_at"]) >= at):
            left += 1
            continue
        target = out / "records" / "checkpoints" / path.name
        if ids == rec["session_ids"]:
            shutil.copy2(path, target)
        else:
            rec["session_ids"] = ids
            target.write_text(json.dumps(rec, sort_keys=True, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        taken += 1
    return taken, left


def copy_store_at(store: StorePaths, at: datetime, reachable: set[str], out: Path) -> str:
    """Copies the store as it stood at `at`; returns the counts to print. Exits when a kept file
    still holds a later time."""
    whole, spanning, left = sessions_at(store, at)
    copy_sessions(store, whole | spanning, out)
    copied = replace(store, raw=out / "raw", records=out / "records")
    for path in (copied.raw / "sessions").glob("*.jsonl"):
        m = RAW_NAME.fullmatch(path.name)
        if m["pc"] and datetime.strptime(m["pc"], "pc%Y%m%dT%H%M%SZ-").replace(tzinfo=timezone.utc) >= at:
            path.unlink()
    config = with_account_ids(load_config(store.root), store)
    cut = {sid for sid in sorted(spanning) if cut_session(copied, sid, at, config)}
    taken, dropped = copy_checkpoints(store, reachable, whole | cut, out, at)
    late = late_files(copied, at)
    if late:
        sys.exit(f"kept files with a time at or after {at.isoformat()}: {', '.join(late)}; nothing was written")
    before = at.timestamp() - 1
    files = [p for p in out.rglob("*") if p.is_file()]
    for path in files:
        os.utime(path, (before, min(path.stat().st_mtime, before)))
    raw_files = sum(1 for p in files if p.suffix == ".jsonl")
    return (f"  sessions:    {len(whole)} kept as stored, {len(cut)} cut ({raw_files} raw files), "
            f"{len(left) + len(spanning - cut)} left out\n"
            f"  checkpoints: {taken} kept, {dropped} left out")


def make_bundle(repo: Path, sha: str, branch: str, target: Path) -> None:
    """A bundle holding only `branch` at `sha`, cut in a scratch clone so the repository's refs stay as they are."""
    with tempfile.TemporaryDirectory(prefix="wscontext-snapshot-") as tmp:
        scratch = Path(tmp) / "scratch.git"
        git("clone", "-q", "--bare", "--no-tags", "--single-branch", "--branch", branch, str(repo), str(scratch), cwd=Path(tmp))
        git("update-ref", f"refs/heads/{branch}", sha, cwd=scratch)
        git("bundle", "create", "-q", str(target.resolve()), f"refs/heads/{branch}", cwd=scratch)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("repo", type=Path)
    parser.add_argument("--commit", required=True, help="the commit the branch is cut at")
    where = parser.add_mutually_exclusive_group(required=True)
    where.add_argument("--at", type=datetime.fromisoformat, metavar="TIME",
                       help="keep what was stored before this time, with its time zone; a session that spans it is cut")
    where.add_argument("--before-session", metavar="ID",
                       help="keep the sessions that started before this one and have no entry at or after its start (an ID prefix works)")
    parser.add_argument("--out", type=Path, required=True, help="a new or empty folder")
    parser.add_argument("--branch", default="master")
    parser.add_argument("--deselect", action="append", default=[], metavar="NODE",
                        help="a test the subject's suite leaves out; repeatable")
    args = parser.parse_args(argv)
    if args.out.exists() and any(args.out.iterdir()):
        sys.exit(f"{args.out} is not empty")
    if args.at and args.at.tzinfo is None:
        parser.error("--at needs a time zone, such as 2026-01-31T10:00:00Z")
    store = StorePaths.resolve(args.repo)
    try:
        sha = git("rev-parse", "--verify", f"{args.commit}^{{commit}}", cwd=store.root).strip()
        git("merge-base", "--is-ancestor", sha, args.branch, cwd=store.root)
    except GitError as e:
        sys.exit(f"{args.commit} is not a commit on {args.branch}: {e}")
    reachable = set(git("rev-list", sha, cwd=store.root).split())
    if args.before_session:
        kept, left = started_before(store, args.before_session)

    args.out.mkdir(parents=True, exist_ok=True)
    try:
        make_bundle(store.root, sha, args.branch, args.out / "repo.bundle")
        if args.at:
            counts = copy_store_at(store, args.at, reachable, args.out / "store")
        else:
            raw_files = copy_sessions(store, kept, args.out / "store")
            taken, dropped = copy_checkpoints(store, reachable, kept, args.out / "store")
            counts = (f"  sessions:    {len(kept)} kept ({raw_files} raw files), {len(left)} left out\n"
                      f"  checkpoints: {taken} kept, {dropped} left out")
    except BaseException:
        if args.at:  # a half-cut copy still holds the later part
            shutil.rmtree(args.out)
        raise
    suite = shlex.join([".venv/bin/pytest", "-q", "-x", *(a for n in args.deselect for a in ("--deselect", n))])
    (args.out / "subject.toml").write_text(SUBJECT_TOML.format(branch=args.branch, suite=json.dumps(suite)),
                                           encoding="utf-8")
    print(f"snapshot of {args.branch} at {sha[:12]} in {args.out}\n{counts}")
    if args.at:
        dated = [line.split() for line in git("log", "--format=%h %cI", sha, cwd=store.root).splitlines()]
        late = [short for short, date in dated if when(date) >= args.at]
        if late:
            print(f"  WARNING: {len(late)} commit(s) in the bundle are dated at or after the cut: {', '.join(late)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
