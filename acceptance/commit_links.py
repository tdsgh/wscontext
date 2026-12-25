"""Replays the commit-link rule on a repository's past commits, from its stored sessions.

    .venv/bin/python acceptance/commit_links.py [--repo PATH] [--known FILE]

Reads only: nothing is written to the store, the repository or its refs. No Claude Code session,
no API usage.

For each commit of HEAD that has a link today (a checkpoint record or an `AI-Session` trailer) it
prints that link and the one the rule gives, then one line of totals. The decision is the Git
hook's own (`linked_sessions`); only its two inputs are rebuilt from the transcripts, subagents
included:

- made the commit: a shell call with `git commit` that was running when the commit was made:
  the commit time lies between the call and its result, with 2 seconds of tolerance at each end;
- uncommitted edits: the file edits made before the commit, of files that no earlier commit has
  taken since.

Exits 1 when a commit loses every session it links to today, unless `--known` lists the commit:
one `<sha> <reason>` per line.
"""

import argparse
import os
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from wscontext.adapters.claude_code import ClaudeCodeAdapter  # noqa: E402
from wscontext.capture.handlers import EDIT_TOOLS  # noqa: E402
from wscontext.capture.state import parse_time  # noqa: E402
from wscontext.config import Config, load_config  # noqa: E402
from wscontext.githooks.handlers import commit_links, linked_sessions  # noqa: E402
from wscontext.gitutil import git, git_bytes  # noqa: E402
from wscontext.history.branch import ls_blobs, read_blob, read_tip  # noqa: E402
from wscontext.redact.redactor import redact_text  # noqa: E402
from wscontext.store.paths import StorePaths  # noqa: E402
from wscontext.store.records import (RecordError, read_checkpoint,  # noqa: E402
                                     read_session)

SHELL_TOOLS = {"Bash", "PowerShell"}
# `git commit`, with Git's own options between the two words; not `commit-tree`
WORD = r"""(?:[^\s"']|"[^"]*"|'[^']*')+"""  # one shell word, quoted parts included
GIT_COMMIT = re.compile(rf"\bgit(?:\.exe)?(?:\s+-[Cc]\s+{WORD}|\s+--[\w-]+(?:={WORD})?)*\s+commit(?![\w-])")
SLACK = 2  # seconds a commit time may lie outside the call that made it
# a call that did not run or failed: the hook that lists an edit does not fire for it
FAILED = ("<tool_use_error>", "The user doesn't want to proceed")
RAW = re.compile(r"raw/sessions/\d{4}-\d\d-\d\d-(?P<sid>[^/]+?)\.jsonl")
SUBAGENT = re.compile(r"raw/subagents/(?P<sid>[^/]+)/[^/]+\.jsonl")
SNAPSHOT = re.compile(r"pc\d{8}T\d{6}Z-")


def transcripts(store: StorePaths, scratch: Path) -> dict[str, list[tuple[Path, bool]]]:
    """Each stored session's transcript files, as (file, is a subagent's). A file that only the
    history ref still has is copied to `scratch`."""
    found = {p.relative_to(store.local).as_posix(): p
             for p in [*(store.raw / "sessions").glob("*.jsonl"),
                       *(store.raw / "subagents").glob("*/*.jsonl")]}
    tip = read_tip(store)
    for name in ls_blobs(store, tip) if tip else ():
        if name not in found and (RAW.fullmatch(name) or SUBAGENT.fullmatch(name)):
            found[name] = scratch / f"{len(found)}.jsonl"
            found[name].write_bytes(read_blob(store, name))
    sessions: dict[str, list[tuple[Path, bool]]] = {}
    for name, path in sorted(found.items()):
        main = RAW.fullmatch(name)
        match = main or SUBAGENT.fullmatch(name)
        # a snapshot taken before a compaction holds nothing the session's copy does not
        if match and not (main and SNAPSHOT.match(main["sid"])):
            sessions.setdefault(match["sid"], []).append((path, not main))
    return sessions


def worktrees(store: StorePaths) -> list[str]:
    out = git("worktree", "list", "--porcelain", "-z", cwd=store.root)
    return [line.removeprefix("worktree ") for line in out.split("\0")
            if line.startswith("worktree ")]


def repo_relative(path: str, roots: list[str]) -> str | None:
    """`path` relative to the worktree that holds it; `roots` come longest first."""
    real = Path(os.path.realpath(path))
    for root in roots:
        if real.is_relative_to(root):
            return real.relative_to(root).as_posix()
    return None


def calls(store: StorePaths, config: Config) -> tuple[list[tuple[float, float, str]],
                                                     list[tuple[str, str, str]], set[str]]:
    """From the stored sessions: (start, result time, session) of every `git commit` call, every
    file edit as (time, path, session), and the sessions with a transcript."""
    commits, edits = [], []
    trees = worktrees(store)
    adapter = ClaudeCodeAdapter()
    with tempfile.TemporaryDirectory() as tmp:
        stored = transcripts(store, Path(tmp))
        for sid, files in stored.items():
            roots = list(trees)
            try:  # the worktree the session ran in, which may be gone or have moved since
                roots.append(read_session(store, sid).worktree or str(store.root))
            except (OSError, RecordError):
                pass
            roots = sorted({os.path.realpath(r) for r in roots}, key=len, reverse=True)
            for path, sidechain in files:
                for use in adapter.tool_uses(path, sidechain=sidechain):
                    if use.result is None or not use.timestamp:
                        continue
                    command = use.input.get("command")
                    if use.name in SHELL_TOOLS:
                        if isinstance(command, str) and GIT_COMMIT.search(command):
                            commits.append((parse_time(use.started), parse_time(use.timestamp),
                                            sid))
                        continue
                    edited = use.input.get("file_path") or use.input.get("notebook_path")
                    if use.name not in EDIT_TOOLS or not isinstance(edited, str) \
                            or use.result.startswith(FAILED):
                        continue
                    rel = repo_relative(edited, roots)
                    if rel is not None:
                        edits.append((use.timestamp, redact_text(rel, config)[0], sid))
    return commits, sorted(edits, key=lambda e: parse_time(e[0])), set(stored)


def history(store: StorePaths) -> list[tuple[str, int, set[str]]]:
    """Every commit of HEAD, oldest first: SHA, commit time and files. A merge's files are those
    that differ from every side, as for the Git hook."""
    out = git_bytes("-c", "log.showRoot=true", "log", "--reverse", "--date-order", "-z",
                    "--no-show-signature", "--no-renames", "--name-only", "--diff-merges=combined",
                    "--format=%x01%H %ct", "HEAD", cwd=store.root)
    found = []
    for chunk in out.split(b"\x01")[1:]:
        head, _, names = chunk.partition(b"\0")
        sha, at = head.decode().split()
        found.append((sha, int(at), {os.fsdecode(n) for n in names.removeprefix(b"\n").split(b"\0")
                                     if n}))
    return found


def replay(store: StorePaths, config: Config) -> list[tuple[str, list[str], list[str], list[str]]]:
    """For each commit that has a link today, oldest first: SHA, today's sessions, the rule's
    sessions, and those of today's that have no stored transcript."""
    commits = history(store)
    if not commits:
        return []
    trailers = commit_links(store, [sha for sha, _, _ in commits])
    made, edits, stored = calls(store, config)
    listed: dict[str, dict[str, str]] = {}
    rows, at = [], 0
    for sha, time, files in commits:
        # a commit time has whole seconds: an edit within that second came before it
        while at < len(edits) and parse_time(edits[at][0]) < time + 1:
            stamp, path, sid = edits[at]
            listed.setdefault(path, {})[sid] = stamp
            at += 1
        today = list(trailers.get(sha, ("", []))[1])
        try:
            today += read_checkpoint(store, sha).session_ids
        except (OSError, RecordError):
            pass
        if today:
            today = list(dict.fromkeys(today))
            callers = [sid for start, end, sid in sorted(made)
                       if start - SLACK <= time <= end + SLACK]
            new = []
            for caller in dict.fromkeys(callers or [None]):
                new += linked_sessions(caller, listed, files, config)
            rows.append((sha, today, list(dict.fromkeys(new)),
                         [s for s in today if s not in stored]))
        # as after the commit: its files have no change left
        taken = files | {redact_text(f, config)[0] for f in files}
        for path in taken & listed.keys():
            del listed[path]
    return rows


def known_losses(path: Path) -> dict[str, str]:
    known = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        sha, _, reason = line.strip().partition(" ")
        if len(sha) < 7 or not reason.strip():
            raise ValueError(f"{path}: not `<sha> <reason>`: {line!r}")
        known[sha] = reason.strip()
    return known


def group(today: list[str], new: list[str]) -> str:
    if not set(today) & set(new):
        return "no session left"
    if set(new) - set(today):
        return "new session"
    return "same" if set(new) == set(today) else "fewer sessions"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", type=Path, default=Path("."))
    parser.add_argument("--known", type=Path, help="accepted losses, one `<sha> <reason>` per line")
    args = parser.parse_args(argv)
    try:
        known = known_losses(args.known) if args.known else {}
    except (OSError, ValueError) as e:
        print(e, file=sys.stderr)
        return 2
    store = StorePaths.resolve(args.repo)
    totals = dict.fromkeys(("same", "fewer sessions", "new session", "no session left"), 0)
    lost = []
    for sha, today, new, unstored in replay(store, load_config(store.root)):
        verdict = group(today, new)
        totals[verdict] += 1
        note = ""
        if verdict == "no session left":
            reason = next((r for s, r in known.items() if sha.startswith(s)), None)
            if reason is None:
                lost.append(sha)
            note = f" (known: {reason})" if reason else " (NOT ACCEPTED)"
        if unstored:
            note += f" (no stored transcript: {', '.join(s[:8] for s in unstored)})"
        print(f"{sha[:8]}  today {','.join(s[:8] for s in today)}  "
              f"new {','.join(s[:8] for s in new) or '-'}  {verdict}{note}")
    print(f"{sum(totals.values())} linked commits: "
          + ", ".join(f"{count} {name}" for name, count in totals.items()))
    if lost:
        print(f"FAIL: {len(lost)} commit(s) with no session left: {', '.join(s[:8] for s in lost)}",
              file=sys.stderr)
    return 1 if lost else 0


if __name__ == "__main__":
    sys.exit(main())
