"""The benchmark snapshot: the sessions and checkpoints before a cut, and a bundle at the cut commit."""

import json
import shlex
import sys
from pathlib import Path

import pytest

from conftest import run_git

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "acceptance"))
import benchmark as bm  # noqa: E402
import snapshot_subject as ss  # noqa: E402

from wscontext.config import Config  # noqa: E402
from wscontext.store.paths import StorePaths  # noqa: E402
from wscontext.store.records import CheckpointRecord, SessionRecord, write_checkpoint, write_session  # noqa: E402

OLD, MID, LATE, CUT, AFTER = "s-old", "s-mid", "s-late", "s-cut", "s-after"
CTX = {"cwd": "/w", "version": "2.1.0", "gitBranch": "main", "entrypoint": "cli", "userType": "external"}


def transcript(sid: str, stamp: str, sidechain: bool = False) -> bytes:
    ctx = {**CTX, "sessionId": sid, "timestamp": stamp, **({"isSidechain": True, "agentId": "a1"} if sidechain else {})}
    return json.dumps({"type": "user", "uuid": "u0", "message": {"role": "user", "content": "go"}, **ctx}).encode() + b"\n"


def commit(repo: Path, name: str) -> str:
    (repo / name).write_text(name)
    run_git(repo, "add", name)
    run_git(repo, "commit", "-q", "-m", name)
    return run_git(repo, "rev-parse", "HEAD").strip()


def session(store: StorePaths, sid: str, started: str, ended: str | None, last: str, sub_last: str | None = None) -> None:
    """A session record, its transcript whose last entry is at `last`, a snapshot, and a subagent file."""
    write_session(store, SessionRecord(session_id=sid, author="a@b.c", started_at=started, ended_at=ended), Config())
    raw = store.raw / "sessions"
    raw.mkdir(parents=True, exist_ok=True)
    (raw / f"2026-11-0{started[9]}-{sid}.jsonl").write_bytes(transcript(sid, last))
    (raw / f"2026-11-0{started[9]}-pc20261101T000000Z-{sid}.jsonl").write_bytes(transcript(sid, last))
    (store.raw / "subagents" / sid).mkdir(parents=True)
    (store.raw / "subagents" / sid / "agent.jsonl").write_bytes(transcript(sid, sub_last or started, sidechain=True))


@pytest.fixture
def world(git_repo):
    store = StorePaths.resolve(git_repo)
    session(store, OLD, "2026-11-01T10:00:00+00:00", "2026-11-01T11:00:00+00:00", "2026-11-01T10:59:00Z")
    session(store, MID, "2026-11-02T10:00:00+00:00", "2026-11-02T11:00:00+00:00", "2026-11-02T10:59:00Z")
    # closed late: its record says it ended after the cut, but its last entry is before it
    session(store, LATE, "2026-11-03T10:00:00+00:00", "2026-11-05T11:00:00+00:00", "2026-11-03T12:00:00Z")
    session(store, CUT, "2026-11-04T10:00:00+00:00", None, "2026-11-04T10:00:00Z")
    session(store, AFTER, "2026-11-05T10:00:00+00:00", None, "2026-11-05T10:00:00Z")
    cut = commit(git_repo, "b.txt")
    past = commit(git_repo, "c.txt")
    older = run_git(git_repo, "rev-parse", f"{cut}~1").strip()
    for sha, ids in ((cut, [OLD, MID]), (older, [OLD, AFTER]), (past, [OLD]), ("f" * 40, [OLD])):
        write_checkpoint(store, CheckpointRecord(sha=sha, author="a@b.c", session_ids=ids), Config())
    return git_repo, store, cut, past


def snapshot(repo, out, before="s-cut", sha=None):
    return ss.main([str(repo), "--commit", sha, "--before-session", before, "--out", str(out), "--branch", "main"])


def test_a_session_before_the_cut_is_kept_with_its_raw_files_and_one_after_it_is_left_out(world, tmp_path, capsys):
    repo, store, cut, _ = world
    assert snapshot(repo, tmp_path / "out", sha=cut) == 0
    kept = tmp_path / "out" / "store"
    # LATE has an `ended_at` after the cut but no entry after it
    assert sorted(p.stem for p in (kept / "records" / "sessions").glob("*.json")) == [LATE, MID, OLD]
    assert sorted(p.name for p in (kept / "raw" / "sessions").iterdir()) == sorted(
        [f"2026-11-01-{OLD}.jsonl", f"2026-11-01-pc20261101T000000Z-{OLD}.jsonl",
         f"2026-11-02-{MID}.jsonl", f"2026-11-02-pc20261101T000000Z-{MID}.jsonl",
         f"2026-11-03-{LATE}.jsonl", f"2026-11-03-pc20261101T000000Z-{LATE}.jsonl"])
    assert sorted(p.name for p in (kept / "raw" / "subagents").iterdir()) == [LATE, MID, OLD]
    assert "3 kept" in capsys.readouterr().out


@pytest.mark.parametrize(("own", "sub"), [("2026-11-04T10:00:01Z", None), (None, "2026-11-04T10:00:00Z")])
def test_a_session_with_an_entry_at_or_after_the_cut_stops_the_snapshot(world, tmp_path, own, sub):
    repo, store, cut, _ = world
    spans = "s-span"
    session(store, spans, "2026-11-03T20:00:00+00:00", "2026-11-03T21:00:00+00:00", own or "2026-11-03T20:30:00Z",
            sub_last=sub or None)
    with pytest.raises(SystemExit, match=spans):
        snapshot(repo, tmp_path / "out", sha=cut)
    assert not (tmp_path / "out").exists()


def test_a_checkpoint_past_the_commit_is_left_out_and_one_without_kept_sessions_too(world, tmp_path):
    repo, store, cut, past = world
    snapshot(repo, tmp_path / "out", sha=cut)
    shas = {p.stem for p in (tmp_path / "out" / "store" / "records" / "checkpoints").glob("*.json")}
    assert past not in shas and "f" * 40 not in shas
    # the one naming a kept and a later session survives with the kept one only
    older = run_git(repo, "rev-parse", f"{cut}~1").strip()
    assert shas == {cut, older}
    rec = json.loads((tmp_path / "out" / "store" / "records" / "checkpoints" / f"{older}.json").read_text())
    assert rec["session_ids"] == [OLD]


def test_a_checkpoint_naming_only_later_sessions_is_left_out(world, tmp_path):
    repo, store, cut, _ = world
    write_checkpoint(store, CheckpointRecord(sha=cut, author="a@b.c", session_ids=[AFTER]), Config())
    snapshot(repo, tmp_path / "out", sha=cut)
    assert not (tmp_path / "out" / "store" / "records" / "checkpoints" / f"{cut}.json").exists()


def test_the_bundle_checks_out_at_the_commit_with_one_branch(world, tmp_path):
    repo, _, cut, past = world
    snapshot(repo, tmp_path / "out", sha=cut)
    clone = tmp_path / "clone"
    run_git(tmp_path, "clone", "-q", "--branch", "main", str(tmp_path / "out" / "repo.bundle"), str(clone))
    assert run_git(clone, "rev-parse", "HEAD").strip() == cut
    assert past not in run_git(clone, "rev-list", "--all").split()
    assert run_git(repo, "rev-parse", "HEAD").strip() == past  # the repository's branch did not move


def test_the_subject_loads_with_the_runners_loader(world, tmp_path):
    repo, _, cut, _ = world
    snapshot(repo, tmp_path / "out", sha=cut)
    subject = bm.load_subject(tmp_path / "out")
    assert subject.bundle.is_file() and (subject.store / "records").is_dir() and (subject.store / "raw").is_dir()
    assert (subject.suite, subject.setup, subject.tools) == (".venv/bin/pytest -q -x", "uv-venv", "Bash(.venv/bin/pytest:*)")
    assert subject.branch == "main"


def test_each_deselected_test_is_left_out_of_the_subjects_suite(world, tmp_path):
    repo, _, cut, _ = world
    ss.main([str(repo), "--commit", cut, "--before-session", "s-cut", "--out", str(tmp_path / "out"),
             "--branch", "main", "--deselect", "tests/a.py::t", "--deselect", "tests/b.py::u[x y]"])
    suite = bm.load_subject(tmp_path / "out").suite
    assert shlex.split(suite) == [".venv/bin/pytest", "-q", "-x",
                                  "--deselect", "tests/a.py::t", "--deselect", "tests/b.py::u[x y]"]


def test_a_session_prefix_must_match_one_session_and_a_used_folder_is_refused(world, tmp_path):
    repo, _, cut, _ = world
    with pytest.raises(SystemExit, match="0 stored sessions match"):
        snapshot(repo, tmp_path / "out", before="zzz", sha=cut)
    with pytest.raises(SystemExit, match="5 stored sessions match"):
        snapshot(repo, tmp_path / "out", before="s-", sha=cut)
    (tmp_path / "used").mkdir()
    (tmp_path / "used" / "x").write_text("")
    with pytest.raises(SystemExit, match="not empty"):
        snapshot(repo, tmp_path / "used", sha=cut)


AT = "2026-11-02T10:30:00Z"  # inside MID's session


def at(clock: str) -> str:
    return f"2026-11-02T{clock}:00.000Z"


def line(clock: str | None, kind: str, content, agent: str | None = None, **more) -> dict:
    return {"type": kind, "message": {"role": kind, "content": content, **more.pop("message", {})}, "sessionId": MID,
            **CTX, **({"timestamp": at(clock)} if clock else {}),
            **({"isSidechain": True, "agentId": agent} if agent else {}), **more}


def edit(clock: str, path: str, tool_id: str, tokens: int, agent: str | None = None) -> dict:
    return line(clock, "assistant", [{"type": "tool_use", "id": tool_id, "name": "Edit", "input": {"file_path": path}}],
                agent, message={"id": f"m-{tool_id}", "usage": {"input_tokens": tokens, "output_tokens": 1}})


def agent_named(clock: str, agent: str) -> dict:
    return line(clock, "user", [{"type": "tool_result", "tool_use_id": "x", "content": "ok"}], toolUseResult={"agentId": agent})


def put(path: Path, *lines: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"".join(json.dumps(entry).encode() + b"\n" for entry in lines))


@pytest.fixture
def spanning(world):
    """MID gets three turns, with AT inside the second one, and a record written at its end."""
    repo, store, cut, past = world
    here = f"{repo.resolve()}/"
    put(store.raw / "sessions" / f"2026-11-02-{MID}.jsonl",
        line("10:00", "user", "first", cwd=here), edit("10:05", here + "one.py", "t1", 10), agent_named("10:10", "done"),
        line("10:20", "user", "second"), edit("10:25", here + "two.py", "t2", 100), {"type": "ai-title", "aiTitle": "early title"},
        edit("10:30", here + "late.py", "t3", 1000), {"type": "ai-title", "aiTitle": "late title"},
        # written after the cut, though its own time is earlier
        line("10:28", "user", [{"type": "tool_result", "tool_use_id": "t2", "content": "late result"}]),
        agent_named("10:40", "later"), line("10:50", "user", "third"), edit("10:55", here + "late.py", "t4", 1000))
    agents = store.raw / "subagents" / MID
    (agents / "agent.jsonl").unlink()
    put(agents / "done.jsonl", line("10:06", "user", "work", "done"), edit("10:07", here + "agent.py", "a1", 1, "done"))
    put(agents / "running.jsonl", line("10:26", "user", "work", "running"), edit("10:27", here + "running.py", "a2", 1, "running"),
        edit("10:31", here + "late_agent.py", "a3", 1, "running"))
    put(agents / "later.jsonl", line("10:35", "user", "work", "later"), edit("10:36", here + "late_agent.py", "a4", 1, "later"))
    for stamp, clock in (("20261102T101500Z", "10:05"), ("20261102T104500Z", "10:40")):
        put(store.raw / "sessions" / f"2026-11-02-pc{stamp}-{MID}.jsonl", line(clock, "user", "first"))
    (store.raw / "sessions" / f"2026-11-02-pc20261101T000000Z-{MID}.jsonl").unlink()
    write_session(store, SessionRecord(
        session_id=MID, author="a@b.c", branch="main", worktree=str(repo.resolve()), head_start="1" * 40, head_end="2" * 40,
        started_at="2026-11-02T10:00:00+00:00", ended_at="2026-11-02T11:00:00+00:00", ended_by="session-end",
        files_touched=["agent.py", "late.py", "one.py", "shell_late.py"], subagents=["done", "later", "running"],
        tool_calls={"edit": 8}, ctx_calls={"find": 3}, tokens={"input": 2110, "output": 4}, prompts=3, plan_hints=1,
        prompt_brief_tokens=50, prompt_brief_sessions=[AFTER], transcript_bytes={"source": 9, "stored": 9}), Config())
    return repo, store, cut, past


def snapshot_at(repo, out, sha, moment=AT):
    return ss.main([str(repo), "--commit", sha, "--at", moment, "--out", str(out), "--branch", "main"])


def files_of(folder: Path) -> dict[str, bytes]:
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*") if p.is_file()}


def test_a_session_that_spans_the_time_keeps_its_earlier_part_only(spanning, tmp_path, capsys):
    repo, store, cut, _ = spanning
    before = files_of(store.raw) | files_of(store.records)
    assert snapshot_at(repo, tmp_path / "out", cut) == 0
    kept = tmp_path / "out" / "store"
    source = (store.raw / "sessions" / f"2026-11-02-{MID}.jsonl").read_bytes().splitlines(keepends=True)
    # the title without a time follows the line before it: the early one stays, the late one goes
    assert (kept / "raw" / "sessions" / f"2026-11-02-{MID}.jsonl").read_bytes() == b"".join(source[:6])
    # OLD ended before and is copied as it is; the sessions that started later are left out
    assert sorted(p.stem for p in (kept / "records" / "sessions").iterdir()) == [MID, OLD]
    assert (kept / "records" / "sessions" / f"{OLD}.json").read_bytes() == \
        (store.records / "sessions" / f"{OLD}.json").read_bytes()
    assert "1 kept as stored, 1 cut" in capsys.readouterr().out
    assert files_of(store.raw) | files_of(store.records) == before


def test_an_agent_is_cut_at_the_time_too_and_a_later_one_and_a_later_snapshot_are_left_out(spanning, tmp_path):
    repo, store, cut, _ = spanning
    snapshot_at(repo, tmp_path / "out", cut)
    raw = tmp_path / "out" / "store" / "raw"
    agents, source = files_of(raw / "subagents" / MID), files_of(store.raw / "subagents" / MID)
    assert sorted(agents) == ["done.jsonl", "running.jsonl"]
    assert agents["done.jsonl"] == source["done.jsonl"]
    assert agents["running.jsonl"] == b"".join(source["running.jsonl"].splitlines(keepends=True)[:2])
    assert [p.name for p in (raw / "sessions").glob(f"*-pc*{MID}.jsonl")] == [f"2026-11-02-pc20261102T101500Z-{MID}.jsonl"]


def test_the_record_of_a_cut_session_holds_nothing_of_its_later_part(spanning, tmp_path):
    repo, _, cut, _ = spanning
    snapshot_at(repo, tmp_path / "out", cut)
    raw = tmp_path / "out" / "store" / "raw"
    rec = json.loads((tmp_path / "out" / "store" / "records" / "sessions" / f"{MID}.json").read_text())
    stored = sum(p.stat().st_size for p in [raw / "sessions" / f"2026-11-02-{MID}.jsonl", *(raw / "subagents" / MID).iterdir()])
    assert rec.pop("transcript_bytes")["stored"] == stored
    turns = [(t["started_at"], t["ended_at"], t["tokens"]) for t in rec.pop("turns")]
    assert turns == [(at("10:00"), at("10:05"), {"input": 10, "output": 1}),
                     (at("10:20"), at("10:25"), {"input": 100, "output": 1})]
    calls = rec.pop("tool_calls")
    assert sum(calls.values()) == 4
    assert rec == {
        "session_id": MID, "author": "a@b.c", "agent": "claude-code", "branch": "main", "worktree": str(repo.resolve()),
        "head_start": "1" * 40, "started_at": "2026-11-02T10:00:00+00:00", "ended_at": at("10:25"),
        "files_touched": ["agent.py", "one.py", "running.py", "two.py"], "subagents": ["done", "running"], "ctx_calls": {},
        "tokens": {"input": 110, "output": 2}, "prompts": 2, "schema_version": SessionRecord.CURRENT_SCHEMA,
        **dict.fromkeys(["head_end", "ended_by", "retrieval", "brief_tokens", "prompt_brief_tokens", "prompt_brief_sessions",
                         "imported_at", "plan_hints"])}


def test_a_session_that_only_closed_after_the_time_keeps_its_transcript_and_ends_with_it(spanning, tmp_path):
    repo, store, cut, _ = spanning
    snapshot_at(repo, tmp_path / "out", cut, "2026-11-04T09:00:00Z")
    kept = tmp_path / "out" / "store"
    name = f"2026-11-03-{LATE}.jsonl"
    assert (kept / "raw" / "sessions" / name).read_bytes() == (store.raw / "sessions" / name).read_bytes()
    assert json.loads((kept / "records" / "sessions" / f"{LATE}.json").read_text())["ended_at"] == "2026-11-03T12:00:00Z"


def test_a_session_without_a_line_before_the_time_is_left_out_with_all_its_files(spanning, tmp_path):
    repo, store, cut, _ = spanning
    session(store, "s-empty", "2026-11-02T10:29:00+00:00", None, "2026-11-02T10:31:00Z", sub_last="2026-11-02T10:32:00Z")
    snapshot_at(repo, tmp_path / "out", cut)
    assert not [p for p in (tmp_path / "out" / "store").rglob("*") if "s-empty" in p.name]


def test_a_commit_link_is_kept_only_for_a_commit_of_the_copy_and_when_it_was_made_before_the_time(spanning, tmp_path, capsys):
    repo, store, cut, past = spanning
    older = run_git(repo, "rev-parse", f"{cut}~1").strip()
    for sha, made in ((older, "2026-11-02T10:29:59+00:00"), (cut, "2026-11-02T10:30:00+00:00"), (past, "2026-11-02T10:00:00+00:00")):
        write_checkpoint(store, CheckpointRecord(sha=sha, author="a@b.c", session_ids=[MID, AFTER], created_at=made), Config())
    snapshot_at(repo, tmp_path / "out", cut)
    links = list((tmp_path / "out" / "store" / "records" / "checkpoints").iterdir())
    assert [(p.stem, json.loads(p.read_text())["session_ids"]) for p in links] == [(older, [MID])]
    # the commits themselves are dated now, after the cut: said, as `--commit` chose them
    assert "WARNING: 2 commit(s) in the bundle" in capsys.readouterr().out


def test_no_kept_file_has_a_file_time_at_or_after_the_time(spanning, tmp_path):
    repo, _, cut, _ = spanning
    snapshot_at(repo, tmp_path / "out", cut)
    files = [p for p in (tmp_path / "out" / "store").rglob("*") if p.is_file()]
    assert files and all(p.stat().st_mtime < ss.when(AT).timestamp() for p in files)


def test_a_later_time_in_a_kept_file_stops_the_script_and_removes_the_output(spanning, tmp_path):
    repo, store, cut, _ = spanning
    # its name says it was made before the cut, its content does not
    name = f"2026-11-01-pc20261101T120000Z-{OLD}.jsonl"
    (store.raw / "sessions" / name).write_bytes(transcript(OLD, "2026-11-02T10:30:00Z"))
    with pytest.raises(SystemExit, match=name):
        snapshot_at(repo, tmp_path / "out", cut)
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize("where", [["--at", "2026-11-02T10:30:00"], ["--at", AT, "--before-session", CUT], []])
def test_the_cut_is_named_in_one_way_and_with_a_time_zone(world, tmp_path, where):
    repo, _, cut, _ = world
    with pytest.raises(SystemExit) as stop:
        ss.main([str(repo), "--commit", cut, *where, "--out", str(tmp_path / "out"), "--branch", "main"])
    assert stop.value.code == 2 and not (tmp_path / "out").exists()
