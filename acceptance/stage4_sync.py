"""Stage-4 sync acceptance run: the sync fixes of docs/hist/wscontext-phase-4.md §9 against the installed plugin.

    .venv/bin/python acceptance/stage4_sync.py [--only NAME ...] [--no-claude] [--list] [--keep]

Not part of the offline suite (pytest never collects `acceptance/`). No scenario calls headless
Claude Code, so none spends API usage; `--no-claude` is accepted for the same shape as the other
scripts and changes nothing. Hook events are fed to the real hook entrypoint as hand-written
inputs, as `stage1.py` does with `--no-claude`; `ctx`, Git and the Git hooks are the real ones.
Every repository, bare remote and clone lives under one temporary directory; `ctx init`,
`ctx sync` and `git push` only ever target paths inside it. A remote that refuses is a bare
repository there with a `pre-receive` hook that declines `refs/wscontext/*`.

It reuses the plugin lookup and throwaway-repository helpers of `stage1.py`, `stage2.py` and
`stage3.py`, which sit beside it, and runs `ctx` through the installed plugin's own launcher. It
does not run those scripts; the stage gate runs them separately, unchanged.
"""

import argparse
import json
import os
import re
import shutil
import sys
import tempfile
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from record_corpus import isolation
from stage1 import COMMIT_SCRIPT, PLUGIN_ID, Acc, Fail, check, init_repo, locate_plugin, wait_for
from stage2 import HISTORY_REF, doctor_item, hook, shared_repo
from stage3 import commit_all, session_commit, write

REFUSE = """#!/bin/sh
while read old new ref; do
  case "$ref" in
    refs/wscontext/*) echo "acceptance remote: history refused" >&2; exit 1 ;;
  esac
done
exit 0
"""


# --- helpers -----------------------------------------------------------------------------------

def new_sid(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def sync_state(acc: Acc, repo: Path) -> dict:
    return read_json(acc.store(repo) / "state" / "sync.json")


def notices_pending(acc: Acc, repo: Path) -> dict:
    return read_json(acc.store(repo) / "state" / "notices.json")


def push_runs(acc: Acc, repo: Path) -> list[dict]:
    """The Git worker's history-push runs, from the hooks log, oldest first."""
    runs = []
    try:
        lines = (acc.store(repo) / "logs" / "hooks.jsonl").read_text().splitlines()
    except OSError:
        return runs
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if entry.get("event") == "worker:git-push":
            runs.append(entry)
    return runs


def wait_push_runs(acc: Acc, repo: Path, count: int) -> list[dict]:
    """Wait until the worker has logged `count` pushes. The log line comes after the notice and state."""
    return wait_for(lambda: len(runs := push_runs(acc, repo)) >= count and runs,
                    f"the Git worker to log history push number {count}", 90)


def say(out: str) -> dict:
    return json.loads(out) if out.strip() else {}


def context(out: str) -> str:
    return say(out).get("hookSpecificOutput", {}).get("additionalContext", "")


def start(acc: Acc, repo: Path, sid: str, source: str = "startup") -> str:
    return hook(acc, repo, "SessionStart", sid, source=source)


def finish(acc: Acc, repo: Path, sid: str, **extra) -> None:
    hook(acc, repo, "Stop", sid, **extra)
    hook(acc, repo, "SessionEnd", sid, **extra)
    acc.wait_ended(repo, sid)


def history_blob(acc: Acc, where: Path, path: str) -> dict | None:
    """A JSON file on the history ref of a repository or a bare remote, or None."""
    text = acc.git(where, "show", f"{HISTORY_REF}:{path}", ok=False)
    try:
        data = json.loads(text)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def wait_history(acc: Acc, repo: Path, sid: str, sha: str) -> None:
    """Wait until the local history ref holds the finished session record and the commit's link."""
    wait_for(lambda: (history_blob(acc, repo, f"records/sessions/{sid}.json") or {}).get("ended_at"),
             f"the finished record of {sid} on the local history ref")
    wait_for(lambda: history_blob(acc, repo, f"records/checkpoints/{sha}.json"),
             f"the link for {sha[:12]} on the local history ref")


def wait_remote(acc: Acc, bare: Path, sid: str, finished: bool) -> dict:
    return wait_for(lambda: (r := history_blob(acc, bare, f"records/sessions/{sid}.json"))
                    and bool(r.get("ended_at")) == finished and r,
                    f"the remote's {'finished' if finished else 'unfinished'} record of {sid}")


def code_push(acc: Acc, repo: Path, tag: str):
    """A code commit and `git push origin main`; returns the push, whose stderr is the terminal."""
    write(repo, f"code/{tag}.txt", f"{tag}\n")
    commit_all(acc, repo, f"code {tag}")
    done = acc.run(["git", "push", "origin", "main"], repo)
    check(done.returncode == 0, f"git push of code failed: {done.stderr.strip()[:300]}")
    return done


def refuse_history(bare: Path) -> None:
    path = bare / "hooks" / "pre-receive"
    path.write_text(REFUSE)
    path.chmod(0o755)


def allow_history(bare: Path) -> None:
    (bare / "hooks" / "pre-receive").unlink()


def seeded_repo(acc: Acc, name: str) -> tuple[Path, Path]:
    """A shared repository and its bare remote, with one finished, linked session in the local history."""
    bare, repo = shared_repo(acc, name)
    sid = new_sid("seed")
    sha = session_commit(acc, repo, sid, "seed.py", "seed = 1\n", "seed")
    wait_history(acc, repo, sid, sha)
    return bare, repo


def failed_push(acc: Acc, name: str) -> tuple[Path, Path]:
    """A seeded repository whose remote refuses the history; one `git push` of code has failed it."""
    bare, repo = seeded_repo(acc, name)
    refuse_history(bare)
    code_push(acc, repo, "first")
    last = wait_push_runs(acc, repo, 1)[-1]
    check(last["ok"] is False, f"the history push to a refusing remote did not fail: {last}")
    return bare, repo


# --- scenarios ---------------------------------------------------------------------------------

def push_failure_notice(acc: Acc) -> str:
    bare, repo = failed_push(acc, "notice")
    check(wait_for(lambda: sync_state(acc, repo).get("push"), "the failed push in state/sync.json")["ok"] is False,
          "state/sync.json does not record the push as failed")
    last = sync_state(acc, repo)["push"]
    check(last["remote"] == "origin" and last["error"] and "reject" in last["error"].lower(),
          f"the recorded push failure: {last}")
    first = new_sid("n1")
    message = say(start(acc, repo, first)).get("systemMessage", "")
    check("origin" in message and "ctx sync" in message,
          f"the SessionStart after the failure has no systemMessage naming the remote and ctx sync: {message!r}")
    check(len(message.splitlines()) == 1, f"the notice is not one line: {message!r}")
    hook(acc, repo, "UserPromptSubmit", first, prompt="hello")  # one without a prompt is not listed
    finish(acc, repo, first)
    second = new_sid("n2")
    again = say(start(acc, repo, second))
    check("systemMessage" not in again, f"the notice came a second time: {again.get('systemMessage')!r}")
    hook(acc, repo, "UserPromptSubmit", second, prompt="hello")
    finish(acc, repo, second)
    return "a refused history push left one systemMessage line naming origin and ctx sync at the next SessionStart, none at the one after"


def hook_failures(acc: Acc, repo: Path) -> tuple[dict, int]:
    item = doctor_item(acc, repo, "claude code hooks")
    found = re.search(r", (\d+) failed", item["detail"])
    check(found is not None, f"no failure count in the Claude Code hooks line: {item}")
    return item, int(found.group(1))


def doctor_push(acc: Acc) -> str:
    # Hook-only sessions have no transcript, so their copy worker can fail; count only what the push adds.
    bare, repo = seeded_repo(acc, "doctor")
    _, before = hook_failures(acc, repo)
    refuse_history(bare)
    code_push(acc, repo, "first")
    check(wait_push_runs(acc, repo, 1)[-1]["ok"] is False, "the history push to a refusing remote did not fail")
    reason = sync_state(acc, repo)["push"]["error"]
    hooks, after = hook_failures(acc, repo)
    check(after == before, f"the failed push counts against the Claude Code hooks ({before} failed before, "
                           f"{after} after): {hooks}")
    workers = doctor_item(acc, repo, "git workers")
    check(workers["status"] == "warn" and ", 1 failed" in workers["detail"], f"git workers: {workers}")
    sync = doctor_item(acc, repo, "sync")
    check(sync["status"] == "fail" and reason in sync["detail"] and "ctx sync" in sync.get("fix", ""),
          f"sync after the failure: {sync}")
    allow_history(bare)
    acc.ctx(repo, "sync")
    sync = doctor_item(acc, repo, "sync")
    check(sync["status"] == "ok", f"sync after a working push: {sync}")
    return f"Claude Code hooks failures unchanged by the push ({before}), git workers '1 failed', sync FAIL with '{reason[:40]}', then OK after ctx sync"


def open_session_shared(acc: Acc) -> str:
    from stage4 import transcript  # stage4 imports this module

    bare, a = shared_repo(acc, "open-a")
    sid = new_sid("open")
    # the other clone knows from the shared transcript that the session had a prompt
    path = transcript(acc, a, sid, "first turn")
    extra = {"transcript_path": str(path)}
    hook(acc, a, "SessionStart", sid, source="startup", **extra)
    hook(acc, a, "UserPromptSubmit", sid, prompt="first turn", **extra)
    write(a, "open.py", "one = 1\n")
    sha = commit_all(acc, a, "open one", sid)
    check(acc.trailers(a) == [sid], f"commit trailers {acc.trailers(a)}, wanted {[sid]}")
    acc.checkpoint(a, sha)
    hook(acc, a, "Stop", sid, **extra)  # the turn is over; the session stays open
    acc.git(a, "push", "-q", "origin", "main")
    shared = wait_remote(acc, bare, sid, finished=False)
    b = acc.tmp / "open-b"
    acc.git(acc.tmp, "clone", "-q", str(bare), str(b))
    acc.identify(b)
    init_repo(acc, b)
    acc.ctx(b, "sync")
    seen = wait_for(lambda: acc.session(b, sid), f"clone B to hold session {sid[:8]}", 30)
    check(seen["status"] == "unfinished" and not seen["ended_at"], f"B's session record: status {seen['status']}")
    check(seen["turns"] == len(shared.get("turns", [])), f"B has {seen['turns']} turns, the pushed record {len(shared.get('turns', []))}")
    listed = acc.ctx(b, "sessions").stdout
    check(sid in listed and "unfinished" in listed and "no session" not in listed, f"ctx sessions in B: {listed[:300]}")
    shown = acc.ctx(b, "show", sid).stdout
    check("unfinished" in shown, f"ctx show in B does not mark the session unfinished: {shown[:300]}")
    # the session goes on in A: a second turn and commit, the end, then a push
    first = path.read_text()
    second = transcript(acc, a, sid, "second turn").read_text()
    path.write_text(first + second.replace('"uuid": "u', '"uuid": "v').replace('"id": "m-', '"id": "n-'))
    hook(acc, a, "UserPromptSubmit", sid, prompt="second turn", **extra)
    write(a, "open.py", "one = 1\ntwo = 2\n")
    sha2 = commit_all(acc, a, "open two", sid)
    check(acc.trailers(a) == [sid], f"second commit trailers {acc.trailers(a)}")
    acc.checkpoint(a, sha2)
    finish(acc, a, sid, **extra)
    wait_history(acc, a, sid, sha2)
    final = acc.session(a, sid)
    check(final["turns"] >= 2 and final["turns"] > seen["turns"], f"A's finished record has {final['turns']} turns, B saw {seen['turns']}")
    acc.git(a, "push", "-q", "origin", "main")
    wait_remote(acc, bare, sid, finished=True)
    acc.ctx(b, "sync")
    done = wait_for(lambda: (s := acc.session(b, sid)) and s["ended_at"] and s, "B to show the session finished", 30)
    check(done["status"] == "finished" and done["turns"] == final["turns"],
          f"B after sync: status {done['status']}, {done['turns']} turns, wanted finished and {final['turns']}")
    check("unfinished" not in acc.ctx(b, "show", sid).stdout, "ctx show in B still says unfinished")
    return f"B showed session {sid[:8]} unfinished ({seen['turns']} turns) after A's push mid-session, finished ({done['turns']} turns) after A ended and pushed"


def why_editor_first(acc: Acc) -> str:
    repo = acc.repo("why-editor")
    init_repo(acc, repo)
    early, late = new_sid("early"), new_sid("late")
    for sid in (early, late):
        start(acc, repo, sid)
        hook(acc, repo, "UserPromptSubmit", sid, prompt=f"work as {sid}")
        time.sleep(1.1)  # distinct start times, so only the edit can decide the order

    def edit(sid: str, rel: str, committer: str) -> str:
        write(repo, rel, "a = 1\nb = 2\n")
        hook(acc, repo, "PostToolUse", sid, tool_name="Edit", tool_input={"file_path": str(repo / rel)},
             tool_response={"ok": True})
        sha = commit_all(acc, repo, f"edit {rel}", committer)
        check(set(acc.trailers(repo)) == {early, late}, f"trailers of {rel}'s commit: {acc.trailers(repo)}")
        acc.checkpoint(repo, sha)
        return sha

    edit(late, "by_late.py", early)
    edit(early, "by_early.py", late)

    def order(rel: str) -> list[str]:
        sessions = acc.ctx_json(repo, "why", f"{rel}:1")["results"][0]["sessions"]
        return [s["id"] for s in sessions]

    def look(stage: str) -> None:
        check(order("by_late.py") == [late, early], f"{stage}: why by_late.py lists {order('by_late.py')}, wanted the later session first")
        check(order("by_early.py") == [early, late], f"{stage}: why by_early.py lists {order('by_early.py')}, wanted the earlier session first")

    look("both sessions open")
    for sid in (early, late):
        finish(acc, repo, sid)
    look("both sessions ended")
    return "the session that edited the file comes before the one that committed it; open and ended"


def dry_run(acc: Acc) -> str:
    bare, a = seeded_repo(acc, "dry-a")
    acc.git(a, "push", "-q", "origin", "main")
    wait_for(lambda: HISTORY_REF in acc.git(a, "ls-remote", "origin"), f"the pre-push hook to push {HISTORY_REF}")
    b = acc.tmp / "dry-b"
    acc.git(acc.tmp, "clone", "-q", str(bare), str(b))
    acc.identify(b)
    init_repo(acc, b)
    # A's own session comes before B's push, so A's SessionStart fetch has nothing of B's to bring in
    mine = new_sid("a-only")
    mine_sha = session_commit(acc, a, mine, "a_only.py", "a = 1\n", "a only")
    wait_history(acc, a, mine, mine_sha)
    theirs = new_sid("b-only")
    theirs_sha = session_commit(acc, b, theirs, "b_only.py", "b = 1\n", "b only")
    wait_history(acc, b, theirs, theirs_sha)
    acc.git(b, "push", "-q", "origin", "main")
    wait_remote(acc, bare, theirs, finished=True)
    time.sleep(2)  # detached workers on A settle before its state is recorded
    store = acc.store(a)

    def raw_files() -> list[tuple[str, int]]:
        return sorted((str(p.relative_to(store / "raw")), p.stat().st_size) for p in (store / "raw").rglob("*") if p.is_file())

    before = (acc.git(a, "rev-parse", HISTORY_REF), raw_files(), acc.git(a, "ls-remote", "origin", HISTORY_REF))
    check(acc.session(a, theirs) is None, "A already holds B's session before the dry run")
    out = acc.ctx(a, "sync", "--dry-run").stdout
    check("would fetch: 1 sessions, 1 commit links" in out and theirs in out, f"the incoming half: {out}")
    check("would push: 1 sessions, 1 commit links" in out and mine in out, f"the outgoing half: {out}")
    check(out.index("would fetch") < out.index(theirs) < out.index("would push") < out.index(mine), f"the IDs are on the wrong side: {out}")
    after = (acc.git(a, "rev-parse", HISTORY_REF), raw_files(), acc.git(a, "ls-remote", "origin", HISTORY_REF))
    check(before[0] == after[0], f"--dry-run moved A's local history ref: {before[0][:12]} to {after[0][:12]}")
    check(before[1] == after[1], "--dry-run changed A's raw/ folder")
    check(before[2] == after[2], "--dry-run changed the remote's history ref")
    check(acc.session(a, theirs) is None, "--dry-run brought B's session into A")
    return f"A listed B's session {theirs[:8]} to fetch and its own {mine[:8]} to push; its local ref, raw/ and the remote did not change"


def status_last_results(acc: Acc) -> str:
    bare, repo = seeded_repo(acc, "status")
    acc.ctx(repo, "sync")

    def line(what: str) -> str:
        found = re.search(rf"^last {what}: .*$", acc.ctx(repo, "sync", "--status").stdout, re.M)
        return found.group(0) if found else ""

    check(re.fullmatch(r"last fetch: \S+ ok", line("fetch")), f"after setup and a push, last fetch: {line('fetch')!r}")
    check(re.fullmatch(r"last push: \S+ ok", line("push")), f"after a push, last push: {line('push')!r}")
    acc.git(repo, "remote", "set-url", "origin", str(acc.tmp / "no-such-remote.git"))
    done = acc.ctx(repo, "sync", code=None)
    check(done.returncode != 0, "ctx sync to a remote that does not exist exited 0")
    fetch, push = line("fetch"), line("push")
    check(re.fullmatch(r"last fetch: \S+ failed \(.+\)", fetch), f"after the failed sync, last fetch: {fetch!r}")
    check(re.fullmatch(r"last push: \S+ failed \(.+\)", push), f"after the failed sync, last push: {push!r}")
    acc.git(repo, "remote", "set-url", "origin", str(bare))
    acc.ctx(repo, "sync")
    check(re.fullmatch(r"last push: \S+ ok", line("push")), f"after a working push, last push: {line('push')!r}")
    return f"--status showed ok, then '{fetch.split(' ', 3)[-1][:30]}...' for fetch and push, then ok for push again"


def notice_in_session(acc: Acc) -> str:
    bare, repo = seeded_repo(acc, "in-session")
    live = new_sid("live")
    opened = start(acc, repo, live)
    check("systemMessage" not in say(opened), f"a notice was pending before any failure: {say(opened).get('systemMessage')!r}")
    refuse_history(bare)
    code_push(acc, repo, "first")
    check(wait_push_runs(acc, repo, 1)[-1]["ok"] is False, "the history push to a refusing remote did not fail")
    out = hook(acc, repo, "UserPromptSubmit", live, prompt="hello")
    doc = say(out)
    message = doc.get("systemMessage", "")
    check("origin" in message and "ctx sync" in message, f"UserPromptSubmit systemMessage after the failure: {message!r}")
    given = context(out)
    check(doc["hookSpecificOutput"]["hookEventName"] == "UserPromptSubmit", f"hook output: {doc}")
    check(message in given and "word for word" in given and "outside Claude Code" in given
          and "do not run it yourself" in given,
          f"the agent's line lacks the notice or the instruction not to run ctx sync: {given!r}")
    again = hook(acc, repo, "UserPromptSubmit", live, prompt="and again")
    check("systemMessage" not in say(again) and "history push" not in context(again),
          f"the notice came a second time: {again[:300]!r}")
    finish(acc, repo, live)
    return "an open session got the notice in systemMessage and additionalContext (with the instruction not to run ctx sync) at its next prompt, none at the one after"


def pre_push_reminder(acc: Acc) -> str:
    bare, repo = seeded_repo(acc, "reminder")
    refuse_history(bare)
    one = code_push(acc, repo, "one")
    check("wscontext:" not in one.stderr, f"a reminder before any history push failed: {one.stderr!r}")
    check(wait_push_runs(acc, repo, 1)[-1]["ok"] is False, "the first history push did not fail")
    two = code_push(acc, repo, "two")
    reminders = [ln for ln in two.stderr.splitlines() if "wscontext:" in ln]
    check(len(reminders) == 1 and "the last history push to origin failed" in reminders[0]
          and "Run `ctx sync` in this terminal" in reminders[0], f"the reminder at git push: {two.stderr!r}")
    check(wait_push_runs(acc, repo, 2)[-1]["ok"] is False, "the second history push did not fail")
    check("push-failed" in notices_pending(acc, repo), "no notice is pending after the failed pushes")
    allow_history(bare)
    acc.ctx(repo, "sync")
    check("push-failed" not in notices_pending(acc, repo), "a working ctx sync left the push-failed notice pending")
    three = code_push(acc, repo, "three")
    check("wscontext:" not in three.stderr, f"a reminder after a working ctx sync: {three.stderr!r}")
    check(wait_push_runs(acc, repo, 3)[-1]["ok"] is True, "the history push after the remote accepted again failed")
    check("push-failed" not in notices_pending(acc, repo), "the notice is pending after the working pushes")
    sid = new_sid("after")
    check("systemMessage" not in say(start(acc, repo, sid)), "the next session was told of a failed push")
    hook(acc, repo, "UserPromptSubmit", sid, prompt="hello")
    finish(acc, repo, sid)
    return f"git push printed one reminder line after a failed history push ({reminders[0][:60]}...), none after a working ctx sync, and no notice was pending"


@dataclass
class Scenario:
    name: str
    run: Callable[[Acc], str]
    claude: bool
    what: str


SCENARIOS = [
    Scenario("push_failure_notice", push_failure_notice, False, "a failed background push gives one systemMessage at the next SessionStart (§9)"),
    Scenario("doctor_push", doctor_push, False, "doctor: hooks line clean, git workers 1 failed, sync FAIL with the reason, then OK (§9)"),
    Scenario("open_session_shared", open_session_shared, False, "a session pushed while open shows unfinished in the other clone, then finished (§9)"),
    Scenario("why_editor_first", why_editor_first, False, "ctx why lists first the session that edited the file (§9)"),
    Scenario("dry_run", dry_run, False, "ctx sync --dry-run lists one session each way and changes nothing (§9)"),
    Scenario("status_last_results", status_last_results, False, "ctx sync --status shows the last fetch and push, ok and failed (§9)"),
    Scenario("notice_in_session", notice_in_session, False, "an open session gets the notice at its next prompt, in systemMessage and additionalContext (§9)"),
    Scenario("pre_push_reminder", pre_push_reminder, False, "git push prints the reminder after a failed history push, not after a working ctx sync (§9)"),
]

MANUAL = [
    "In a throwaway clone with sync set to a remote that refuses, push once, then open a new Claude Code session in VS Code and in a terminal: is the one-line notice visible in each, and does the agent ask for `ctx sync` instead of running it (§9)?",
    "In the read-only setup of a real repository, `git push` from a terminal, see the reminder line, run `ctx sync` there and type the passphrase once (§9).",
]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--only", action="append", metavar="NAME", help="run only this scenario (repeatable)")
    parser.add_argument("--no-claude", action="store_true", help="skip scenarios that call claude -p (none do)")
    parser.add_argument("--list", action="store_true", help="list scenarios and exit")
    parser.add_argument("--keep", action="store_true", help="keep the temporary directory")
    parser.add_argument("--model", help="model for headless sessions (unused: no scenario calls claude)")
    parser.add_argument("--max-budget-usd", type=float, default=1.0, help="API spend cap per claude -p call (unused)")
    parser.add_argument("--plugin-root", help="plugin root to run ctx from (default: detected)")
    parser.add_argument("--plugin-data", help="plugin data directory (default: ~/.claude/plugins/data/wscontext-wscontext)")
    args = parser.parse_args(argv)
    names = {s.name for s in SCENARIOS}
    unknown = set(args.only or []) - names
    if unknown:
        parser.error(f"unknown scenario(s): {', '.join(sorted(unknown))}; --list shows them")
    chosen = [s for s in SCENARIOS if (not args.only or s.name in args.only) and not (args.no_claude and s.claude)]
    if args.list:
        for s in SCENARIOS:
            print(f"{s.name:22} {'claude -p' if s.claude else 'offline  '}  {s.what}")
        print("\nmanual checklist:", *MANUAL, sep="\n  - ")
        return 0

    plugin = locate_plugin(args.plugin_root, args.plugin_data)
    print(f"plugin root: {plugin.root}\nplugin version: {plugin.version}\nplugin data: {plugin.data}")
    for tool in ("git", "uv"):
        if shutil.which(tool) is None:
            sys.exit(f"{tool} is not on PATH")
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_TERMINAL_PROMPT": "0", "GIT_EDITOR": "true"}
    tmp = Path(tempfile.mkdtemp(prefix="wscontext-acceptance4-")).resolve()
    print(f"working directory: {tmp}\n")
    acc = Acc(tmp, plugin, args.model, args.max_budget_usd, env, extra=isolation(PLUGIN_ID))
    Path(acc.commit).write_text(COMMIT_SCRIPT)
    Path(acc.commit).chmod(0o755)
    outcomes: list[tuple[str, str]] = []
    manual = list(MANUAL)
    try:
        for s in chosen:
            started = time.monotonic()
            try:
                status, observed = "PASS", s.run(acc)
            except Fail as e:
                status, observed = "FAIL", str(e)
            except Exception as e:  # a broken scenario is a failure, not a crash
                status, observed = "FAIL", f"{type(e).__name__}: {e}"
            outcomes.append((s.name, status))
            print(f"{status:6} {s.name}  {observed}  ({time.monotonic() - started:.0f}s)", flush=True)
        acc.plugin.reconcile()
        print(f"\nran against plugin root {acc.plugin.root}, version {acc.plugin.version}")
        print("\nmanual checklist (not driven by this script):", *manual, sep="\n  - ")
    finally:
        if args.keep:
            print(f"\nkept {tmp}")
        else:
            time.sleep(1)  # let detached workers finish writing
            shutil.rmtree(tmp, ignore_errors=True)
    failed = [n for n, st in outcomes if st == "FAIL"]
    print(f"\n{len(outcomes) - len(failed)} of {len(outcomes)} scenarios passed; failed: {', '.join(failed) or 'none'}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
