"""The one screen of `ctx stats`, for an empty, a healthy and a failing repository."""

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "cli"))

from cli_support import add_session, checkpoint, run_json, spawned, world  # noqa: F401
from conftest import run_git

from wscontext.capture.state import commit_notices_path
from wscontext.cli.main import main
from wscontext.config import Config, StoreConfig
from wscontext.store.paths import StorePaths
from wscontext.store.records import SessionRecord, TurnRecord, write_session
from wscontext.stats import screen


def now(minutes_ago: float = 0, days_ago: float = 0) -> str:
    when = datetime.now(timezone.utc) - timedelta(minutes=minutes_ago, days=days_ago)
    return when.isoformat(timespec="seconds")


def local(stamp: str) -> str:
    return datetime.fromisoformat(stamp).astimezone().strftime("%Y-%m-%d %H:%M")


def log(store, name: str, *rows: dict) -> None:
    store.logs.mkdir(parents=True, exist_ok=True)
    with (store.logs / name).open("a") as f:
        f.writelines(json.dumps(r) + "\n" for r in rows)


def call(command: str, by_claude: bool, days_ago: float = 0) -> list[dict]:
    at = now(days_ago=days_ago)
    argv = command.split()
    rows = [{"ts": at, "source": "cli", "argv": argv, "exit": 0}]
    return rows + ([{"ts": at, "source": "hook", "session_id": "s1", "argv": argv}] if by_claude else [])


def session(store, sid: str, ended: str, **fields) -> None:
    write_session(store, SessionRecord(
        session_id=sid, author="t@example.com", started_at=ended, ended_at=ended,
        turns=[TurnRecord(session_id=sid, author="t", index=0, started_at=ended, ended_at=ended)],
        **fields), Config())


def screen_of(capsys, *argv: str) -> list[str]:
    capsys.readouterr()
    assert main(["stats", *argv]) == 0
    return capsys.readouterr().out.rstrip("\n").splitlines()


def values(capsys, *argv: str) -> dict:
    capsys.readouterr()
    assert main(["stats", "--json", *argv]) == 0
    return json.loads(capsys.readouterr().out)


def set_up(repo: Path) -> None:
    (repo / ".wscontext").mkdir(exist_ok=True)
    (repo / ".wscontext" / "config.toml").touch()


def files(store) -> dict:
    return {p: p.stat().st_mtime_ns for p in store.local.rglob("*") if p.is_file()}


def test_an_empty_repository(git_repo, monkeypatch, capsys, spawned):
    monkeypatch.chdir(git_repo)
    set_up(git_repo)
    assert screen_of(capsys) == [
        "Working   capture is on; no failures in the last 7 days",
        "          no session captured yet",
        "Captured  0 sessions, 1 commit, 0 with a link (0%), 0 B",
        "Used      last 30 days: 0 lookups by Claude, 0 by you; 0 first-prompt briefs, 0 plan hints, 0 commit notices"]
    assert not (git_repo / ".git" / "wscontext").exists() and spawned == []


def test_a_repository_that_is_not_set_up(git_repo, monkeypatch, capsys):
    monkeypatch.chdir(git_repo)
    out = screen_of(capsys)
    assert out[0].startswith("Working   capture is off;")
    assert out[-1] == "Problem   this repository is not set up; run `ctx init`"
    run_git(git_repo, "config", "wscontext.capture", "off")
    assert screen_of(capsys)[-1] == "Problem   capture is switched off in this clone; run `ctx init`"
    assert not (git_repo / ".git" / "wscontext").exists()


def healthy(world) -> str:
    """Two sessions with a prompt, one of them linked to a commit, and calls by both."""
    set_up(world.repo)
    ended = now(minutes_ago=5)
    session(world.store, "s-new", ended, prompt_brief_tokens=40)
    session(world.store, "s-old", now(days_ago=60), prompt_brief_tokens=40)
    checkpoint(world.store, world.c1, ["sess-one"])
    log(world.store, "ctx-calls.jsonl",
        *call("why src/app.py", True), *call("find retry", True), *call("show sess-one", False),
        *call("sessions", False, days_ago=45), *call("impact alpha", True, days_ago=45),
        # setup, health and developer commands are not use
        *call("init", True), *call("doctor", False), *call("stats", False), *call("rebuild", False),
        *call("dev stats queries", True), *call("forget x", False))
    log(world.store, "hooks.jsonl",
        {"ts": now(days_ago=8), "event": "Stop", "ok": False, "error": "old"},
        {"ts": now(), "event": "Stop", "ok": True})
    return ended


def test_a_healthy_repository(world, capsys, spawned):
    ended = healthy(world)
    before = files(world.store)
    out = screen_of(capsys)
    data = values(capsys)
    disk = data["captured"]["disk_bytes"]
    assert out == [
        "Working   capture is on; no failures in the last 7 days",
        f"          last session captured {local(ended)}",
        f"Captured  3 sessions, {data['captured']['commits']} commits, 1 with a link (33%), "
        f"{disk / 1024:.1f} KB",
        "Used      last 30 days: 2 lookups by Claude, 1 by you; 1 first-prompt brief, 0 plan hints, 0 commit notices"]
    assert data["working"] == {"capture": "on", "failures": 0, "failure_days": 7, "last_captured": ended}
    assert (data["captured"]["sessions"], data["captured"]["commits"], data["captured"]["linked"]) == (3, 3, 1)
    assert data["used"]["days"] == 30 and data["problems"] == []
    assert files(world.store) == before and spawned == []  # no log line, no worker


def test_since_moves_only_the_last_line(world, capsys):
    healthy(world)
    wide = values(capsys, "--since", "90d")
    assert (wide["used"]["lookups_by_claude"], wide["used"]["lookups_by_you"],
            wide["used"]["prompt_briefs"], wide["used"]["days"]) == (3, 2, 2, None)
    narrow = values(capsys)
    assert wide["captured"] == narrow["captured"] and wide["working"] == narrow["working"]
    assert screen_of(capsys, "--since", "90d")[-1].startswith(f"Used      since {local(wide['used']['since'])}: ")
    capsys.readouterr()
    assert main(["stats", "--since", "soon"]) == 1


def test_a_session_without_a_prompt_changes_no_count(world, capsys):
    healthy(world)
    before = values(capsys)
    write_session(world.store, SessionRecord(
        session_id="s-empty", author="t@example.com", started_at=now(), ended_at=now(),
        prompts=0, ended_by="session-end"), Config())
    after = values(capsys)
    # its record is a file like any other, so only the size on disk grows
    assert after["captured"].pop("disk_bytes") > before["captured"].pop("disk_bytes")
    before["used"].pop("since"), after["used"].pop("since")
    assert after == before


def test_a_running_session_counts_as_captured_at_its_last_turn(world, capsys):
    set_up(world.repo)
    last = now(minutes_ago=1)
    write_session(world.store, SessionRecord(
        session_id="s-run", author="t@example.com", started_at=now(minutes_ago=90)), Config())
    turns = world.store.state / "turns"
    turns.mkdir(parents=True, exist_ok=True)
    (turns / "s-run.json").write_text(json.dumps(
        {"turns": [{"started_at": last, "ended_at": None}], "prompt_brief_tokens": 7}))
    data = values(capsys)
    assert data["working"]["last_captured"] == last and data["used"]["prompt_briefs"] == 1


def test_a_failing_repository(world, capsys, fixed_values):
    set_up(world.repo)
    (world.repo / ".wscontext" / "config.toml").write_text('[sync]\nremote = "origin"\n')
    log(world.store, "hooks.jsonl",
        {"ts": now(), "event": "Stop", "ok": False, "error": "timeout after 2000 ms"},
        {"ts": now(), "event": "worker:git-push", "ok": False, "error": "refused"})
    world.store.state.mkdir(parents=True, exist_ok=True)
    (world.store.state / "sync.json").write_text(json.dumps(
        {"push": {"ts": "2026-01-02T10:00:00+00:00", "ok": False, "error": "refused"}}))
    raw = world.store.raw / "sessions" / "2026-01-01-new.jsonl"
    raw.write_text(json.dumps({"type": "brand-new-entry", "version": "2.1.357"}) + "\n")
    fixed_values(store=StoreConfig(session_warn_bytes=10, store_warn_bytes=10))
    out = screen_of(capsys)
    assert out[0] == "Working   capture is on; 2 failures in the last 7 days"
    problems = [x for x in out if x.startswith("Problem")]
    assert problems[0] == "Problem   2 hook or worker runs failed in the last 7 days; run `ctx doctor`"
    assert problems[1] == ("Problem   the last push of the shared history failed at "
                           "2026-01-02T10:00:00+00:00; run `ctx sync`")
    assert problems[2].startswith("Problem   unknown transcript entries: brand-new-entry (1)")
    assert problems[2].endswith(": update wscontext; run `ctx doctor`")
    assert "size limits exceeded by the stored history; run `ctx doctor`" in problems[3]
    assert len(problems) == 4
    assert [p["command"] for p in values(capsys)["problems"]] == ["ctx doctor", "ctx sync",
                                                                 "ctx doctor", "ctx doctor"]


def test_doctor_prints_the_last_error_of_a_failed_run(world, capsys):
    set_up(world.repo)
    log(world.store, "hooks.jsonl",
        {"ts": "2026-01-02T10:00:00+00:00", "event": "Stop", "ok": False, "error": "first"},
        {"ts": "2026-01-03T10:00:00+00:00", "event": "Stop", "ok": False, "error": "timeout\nafter 2000 ms"},
        {"ts": "2026-01-04T10:00:00+00:00", "event": "git:post-commit", "ok": False, "error": "OSError: full"},
        {"ts": "2026-01-05T10:00:00+00:00", "event": "worker:git-checkpoint", "ok": True})
    checks = {c["check"]: c for c in json.loads(world.ctx(capsys, "doctor", "--json")[1])["checks"]}
    claude = checks["claude code hooks"]
    assert claude["status"] == "warn" and claude["detail"].endswith(
        "last error, in Stop at 2026-01-03T10:00:00+00:00: timeout after 2000 ms")
    assert "in git:post-commit at 2026-01-04T10:00:00+00:00: OSError: full" in checks["git hook runs"]["detail"]
    assert checks["git workers"]["status"] == "ok"
    assert not any("ctx stats" in c.get("fix", "") for c in checks.values())


def shell_call(world, capsys, monkeypatch, sid: str | None, *argv: str) -> dict:
    """Run `ctx` as a shell of `sid` would, or as a terminal; returns its line in the call log."""
    if sid is None:
        monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    else:
        monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", sid)
    world.ctx(capsys, *argv)
    return json.loads((world.store.logs / "ctx-calls.jsonl").read_text().splitlines()[-1])


def used(capsys) -> tuple[int, int]:
    u = values(capsys)["used"]
    return u["lookups_by_claude"], u["lookups_by_you"]


def hook_line(sid: str, *argv: str) -> dict:
    return {"ts": now(), "source": "hook", "session_id": sid, "argv": list(argv)}


def test_a_call_the_hook_did_not_see_is_claudes_by_the_session_it_ran_in(world, capsys, monkeypatch):
    """A loop or a script: the hook sees no `ctx` there, but the shell names its session."""
    set_up(world.repo)
    assert shell_call(world, capsys, monkeypatch, "s1", "show", "sess-one")["session_id"] == "s1"
    assert used(capsys) == (1, 0)
    assert "session_id" not in shell_call(world, capsys, monkeypatch, None, "sessions")
    assert used(capsys) == (1, 1)


def test_an_unsafe_session_id_is_ignored(world, capsys, monkeypatch):
    set_up(world.repo)
    for unsafe in ("../x", "a b", ""):
        assert "session_id" not in shell_call(world, capsys, monkeypatch, unsafe, "sessions")
    assert used(capsys) == (0, 3)


@pytest.mark.parametrize("seen", [["show", "sess-one"], ["show", "$id"]])
def test_a_call_with_a_hook_line_and_a_session_counts_once(world, capsys, monkeypatch, seen):
    """The hook sees the command text, before the shell expands a variable."""
    set_up(world.repo)
    shell_call(world, capsys, monkeypatch, "s1", "show", "sess-one")
    log(world.store, "ctx-calls.jsonl", hook_line("s1", *seen))
    assert used(capsys) == (1, 0)
    [call_] = run_json(world, capsys, "dev", "stats", "queries")["results"][1]["calls"]
    assert call_["session_id"] == "s1" and call_["exit"] == 0


def test_a_hook_line_of_another_session_does_not_take_the_call(world, capsys, monkeypatch):
    set_up(world.repo)
    shell_call(world, capsys, monkeypatch, "s1", "show", "sess-one")
    log(world.store, "ctx-calls.jsonl", hook_line("s2", "show", "sess-one"))
    calls = run_json(world, capsys, "dev", "stats", "queries")["results"][1]["calls"]
    assert sorted(c["session_id"] for c in calls) == ["s1", "s2"]


def test_a_line_from_before_the_session_was_logged_counts_as_before(world, capsys):
    set_up(world.repo)
    log(world.store, "ctx-calls.jsonl", *call("find retry", True), *call("show sess-one", False),
        # without a session on the CLI line, another argv is another call
        {"ts": now(), "source": "cli", "argv": ["why", "a.py"], "exit": 0}, hook_line("s1", "why", "$f"))
    assert used(capsys) == (2, 2)


def test_plan_hints_of_finished_and_open_sessions_are_counted_in_the_window(world, capsys):
    set_up(world.repo)
    session(world.store, "s-done", now(minutes_ago=5), plan_hints=2)
    session(world.store, "s-old", now(days_ago=60), plan_hints=5)
    # open: an earlier run is in the record, the current one in the turn state
    write_session(world.store, SessionRecord(
        session_id="s-run", author="t@example.com", started_at=now(minutes_ago=30), plan_hints=1,
        prompt_brief_tokens=3), Config())
    turns = world.store.state / "turns"
    turns.mkdir(parents=True, exist_ok=True)
    (turns / "s-run.json").write_text(json.dumps(
        {"turns": [{"started_at": now(minutes_ago=1), "ended_at": None}], "hinted_plans": ["a-plan.md", "b-plan.md"]}))
    assert screen_of(capsys)[-1].endswith("1 first-prompt brief, 5 plan hints, 0 commit notices")
    assert values(capsys)["used"]["plan_hints"] == 5
    assert values(capsys, "--since", "90d")["used"]["plan_hints"] == 10


def test_map_is_a_lookup_and_old_code_and_impact_calls_still_count(world, capsys):
    set_up(world.repo)
    log(world.store, "ctx-calls.jsonl", *call("map src/app.py", True), *call("code alpha", True),
        *call("impact alpha", False))
    used = values(capsys)["used"]
    assert (used["lookups_by_claude"], used["lookups_by_you"]) == (2, 1)


def test_commit_notices_in_the_window_are_counted(world, capsys):
    set_up(world.repo)
    world.store.state.mkdir(parents=True, exist_ok=True)
    commit_notices_path(world.store).write_text(json.dumps({"notices": [
        {"at": now(days_ago=ago), "commit": "a" * 40, "names": [["a.md", "x_y"], ["b.md", "x_y"]]}
        for ago in (60, 3, 0)]}))
    assert screen_of(capsys)[-1].endswith("0 plan hints, 2 commit notices")  # one per notice, not per name
    assert values(capsys)["used"]["commit_notices"] == 2
    assert values(capsys, "--since", "90d")["used"]["commit_notices"] == 3
    assert screen_of(capsys, "--since", "1d")[-1].endswith("0 plan hints, 1 commit notice")


def test_after_is_a_lookup(world, capsys):
    set_up(world.repo)
    log(world.store, "ctx-calls.jsonl", *call("after", True), *call("after HEAD", False))
    used = values(capsys)["used"]
    assert (used["lookups_by_claude"], used["lookups_by_you"]) == (1, 1)
