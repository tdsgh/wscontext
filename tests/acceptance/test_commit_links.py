"""The replay of the commit-link rule: what it takes from stored transcripts, what it prints and
when it fails, on hand-written sessions."""

import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

from conftest import put_store_file, run_git

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "acceptance"))
import commit_links as cl  # noqa: E402

from wscontext.config import Config  # noqa: E402
from wscontext.history.branch import HISTORY_REF  # noqa: E402
from wscontext.store.paths import StorePaths  # noqa: E402

T0 = 1_900_000_000  # the commit times below are seconds after it


def iso(seconds: float) -> str:
    return datetime.fromtimestamp(T0 + seconds, timezone.utc).isoformat()


def transcript(*calls: tuple, sidechain: bool = False) -> bytes:
    """A transcript of tool calls: (seconds, tool, input[, result text]), where seconds is when
    the result came, one second after the call, or (call, result)."""
    lines = []
    for n, (at, name, given, *result) in enumerate(calls):
        common = {"version": "2.1.0", "isSidechain": sidechain}
        start, end = at if isinstance(at, tuple) else (at - 1, at)
        lines.append(common | {"type": "assistant", "timestamp": iso(start), "message": {
            "content": [{"type": "tool_use", "id": f"t{n}", "name": name, "input": given}]}})
        lines.append(common | {"type": "user", "timestamp": iso(end), "message": {
            "content": [{"type": "tool_result", "tool_use_id": f"t{n}",
                         "content": result[0] if result else "ok"}]}})
    return "".join(json.dumps(line) + "\n" for line in lines).encode()


@pytest.fixture
def store(git_repo: Path) -> StorePaths:
    return StorePaths.resolve(git_repo)


def session(store: StorePaths, sid: str, *calls: tuple) -> None:
    put_store_file(store.local, f"raw/sessions/2030-01-01-{sid}.jsonl", transcript(*calls))


def edit(store: StorePaths, at: float, name: str, *result: str) -> tuple:
    return (at, "Edit", {"file_path": str(store.root / name)}, *result)


def shell(at: float | tuple[float, float], command: str = "git commit -m x") -> tuple:
    return (at, "Bash", {"command": command})


def commit(repo: Path, at: int, *files: str, links: tuple[str, ...] = ()) -> str:
    for name in files:
        path = repo / name
        path.write_text((path.read_text() if path.exists() else "") + f"{at}\n")
        run_git(repo, "add", name)
    trailers = "".join(f"\nAI-Session: {sid}" for sid in links)
    date = f"{T0 + at} +0000"
    subprocess.run(["git", "commit", "-q", "--allow-empty", "-m", f"c{at}\n{trailers}"], cwd=repo,
                   check=True, capture_output=True,
                   env=os.environ | {"GIT_COMMITTER_DATE": date, "GIT_AUTHOR_DATE": date})
    return run_git(repo, "rev-parse", "HEAD").strip()


def rows(store: StorePaths) -> dict[str, tuple[list[str], list[str]]]:
    return {sha: (today, new) for sha, today, new, _ in cl.replay(store, Config())}


@pytest.mark.parametrize("start, end, made", [
    (99, 192, True),  # the call goes on long after its commit
    (102, 103, True), (103, 104, False),
    (97, 98, True), (96, 97, False),
])
def test_a_git_commit_call_made_the_commit_when_it_ran_at_that_time(store, start, end, made):
    session(store, "caller", shell((start, end)))
    sha = commit(store.root, 100, "a.txt", links=("caller",))
    assert rows(store)[sha] == (["caller"], ["caller"] if made else [])


@pytest.mark.parametrize("command, made", [
    ("cd sub && git add a.txt && git commit -q -m x", True),
    ("git -C /x -c user.name='A B' --no-pager commit", True),
    ("git commit-tree HEAD^{tree}", False),
    ("git log --oneline; echo commit", False),
])
def test_only_a_git_commit_command_counts(store, command, made):
    session(store, "caller", shell(101, command))
    sha = commit(store.root, 100, "a.txt", links=("caller",))
    assert bool(rows(store)[sha][1]) is made


def test_an_edit_counts_until_a_commit_takes_its_file(store):
    session(store, "editor", edit(store, 50, "a.txt"), edit(store, 50, "b.txt"))
    first = commit(store.root, 100, "a.txt", links=("editor",))
    again = commit(store.root, 200, "a.txt", links=("editor",))
    other = commit(store.root, 300, "b.txt", links=("editor",))
    got = rows(store)
    assert got[first][1] == ["editor"]
    assert got[again][1] == []
    assert got[other][1] == ["editor"]


def test_a_commit_without_a_link_takes_its_files_too(store):
    session(store, "editor", edit(store, 50, "a.txt"))
    unlinked = commit(store.root, 100, "a.txt")
    later = commit(store.root, 200, "a.txt", links=("editor",))
    got = rows(store)
    assert unlinked not in got
    assert got[later][1] == []


def test_a_failed_edit_and_a_later_edit_do_not_count(store):
    session(store, "failed", edit(store, 50, "a.txt", "<tool_use_error>File has not been read"))
    session(store, "later", edit(store, 150, "a.txt"))
    sha = commit(store.root, 100, "a.txt", links=("failed", "later"))
    assert rows(store)[sha][1] == []


def test_the_caller_comes_first_then_the_editors_subagents_included(store):
    session(store, "caller", shell(101))
    put_store_file(store.local, "raw/subagents/parent/a1.jsonl",
                   transcript(edit(store, 40, "a.txt"), sidechain=True))
    session(store, "editor", edit(store, 60, "a.txt"))
    session(store, "bystander", edit(store, 60, "unrelated.txt"))
    sha = commit(store.root, 100, "a.txt", links=("bystander", "editor"))
    assert rows(store)[sha] == (["bystander", "editor"], ["caller", "parent", "editor"])


def test_a_transcript_that_only_the_history_ref_holds_is_read(store, tmp_path, monkeypatch):
    copy = tmp_path / "copy.jsonl"
    copy.write_bytes(transcript(edit(store, 50, "a.txt")))
    monkeypatch.setenv("GIT_INDEX_FILE", str(tmp_path / "index"))
    blob = run_git(store.root, "hash-object", "-w", str(copy)).strip()
    run_git(store.root, "update-index", "--add", "--cacheinfo",
            f"100644,{blob},raw/sessions/2030-01-01-fetched.jsonl")
    tree = run_git(store.root, "write-tree").strip()
    run_git(store.root, "update-ref", HISTORY_REF,
            run_git(store.root, "commit-tree", tree, "-m", "h").strip())
    monkeypatch.delenv("GIT_INDEX_FILE")
    sha = commit(store.root, 100, "a.txt", links=("fetched",))
    assert rows(store)[sha][1] == ["fetched"]


def test_a_merge_takes_only_the_files_that_differ_from_every_side(store):
    repo = store.root
    run_git(repo, "switch", "-qc", "side")
    commit(repo, 100, "side.txt")
    run_git(repo, "switch", "-q", "main")
    commit(repo, 200, "main.txt")
    run_git(repo, "merge", "-q", "--no-commit", "side")
    merge = commit(repo, 300, "resolved.txt")
    assert dict((sha, files) for sha, _, files in cl.history(store))[merge] == {"resolved.txt"}


def snapshot(store: StorePaths) -> tuple:
    files = {p: (p.stat().st_mtime_ns, p.read_bytes())
             for p in store.local.parent.rglob("*") if p.is_file()}
    return files, run_git(store.root, "for-each-ref")


def test_the_report_fails_on_an_unaccepted_loss_and_writes_nothing(store, tmp_path, capsys):
    session(store, "editor-1", edit(store, 50, "a.txt"))
    same = commit(store.root, 100, "a.txt", links=("editor-1",))
    lost = commit(store.root, 200, "a.txt", links=("stranger",))
    before = snapshot(store)

    assert cl.main(["--repo", str(store.root)]) == 1
    out, err = capsys.readouterr()
    assert f"{same[:8]}  today editor-1  new editor-1  same" in out
    assert f"{lost[:8]}  today stranger  new -  no session left (NOT ACCEPTED)" in out
    assert "(no stored transcript: stranger)" in out
    assert "2 linked commits: 1 same, 0 fewer sessions, 0 new session, 1 no session left" in out
    assert lost[:8] in err

    known = tmp_path / "known.txt"
    known.write_text(f"# accepted\n{lost[:8]} made before the session began\n")
    assert cl.main(["--repo", str(store.root), "--known", str(known)]) == 0
    assert "(known: made before the session began)" in capsys.readouterr().out
    assert snapshot(store) == before


def test_an_accepted_exception_needs_a_reason(store, tmp_path, capsys):
    known = tmp_path / "known.txt"
    known.write_text("0123456789\n")
    assert cl.main(["--repo", str(store.root), "--known", str(known)]) == 2
    assert "<reason>" in capsys.readouterr().err
