"""The cases of the reason check: which changes count, and the files a reviewer gets."""

import json
import sys
from pathlib import Path

import pytest

from conftest import run_git
from wscontext.config import Config
from wscontext.store.paths import StorePaths
from wscontext.store.records import (CheckpointRecord, SessionRecord, write_checkpoint,
                                     write_session)

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "acceptance"))
import reason_check as rc  # noqa: E402

RETRY = "The uploader must retry a failed upload with backoff."


@pytest.fixture
def store(git_repo: Path) -> StorePaths:
    store = StorePaths.resolve(git_repo)
    for sid in ("s1", "s2"):
        write_session(store, SessionRecord(session_id=sid, author="ann",
                                           started_at="2026-02-01T08:00:00Z"), Config())
    raw = store.raw / "sessions" / "2026-02-01-s1.jsonl"
    raw.parent.mkdir(parents=True)
    raw.write_text(json.dumps({"type": "user", "version": "2.1.314", "origin": {"kind": "human"},
                               "timestamp": "2026-02-01T09:00:00Z",
                               "message": {"role": "user", "content": RETRY}}) + "\n")
    return store


def commit(store: StorePaths, at: str, message: str, files: dict[str, str | None], *sessions: str,
           trailer: bool = False) -> str:
    for name, text in files.items():
        if text is None:
            (store.root / name).unlink()
        else:
            (store.root / name).write_text(text)
    run_git(store.root, "add", "-A")
    if trailer:
        message += "\n\n" + "\n".join(f"AI-Session: {s}" for s in sessions)
    run_git(store.root, "commit", "-q", "-m", message, "--date", f"2026-02-01T{at}+00:00")
    sha = run_git(store.root, "rev-parse", "HEAD").strip()
    if sessions and not trailer:
        write_checkpoint(store, CheckpointRecord(sha=sha, author="ann", session_ids=list(sessions)),
                         Config())
    return sha


def test_a_case_is_a_file_with_changed_lines_of_another_session(store):
    body = "".join(f"line {n}\n" for n in range(12))
    names = ("own.py", "older.py", "added.py", "moved.py", "gone.py", "doc.md")
    old = commit(store, "10:00:00", "Old", {n: body for n in names} | {"gone.py": "x\n"}, "s1")
    own = commit(store, "10:30:00", "Own", {"own.py": body + "mine\n"}, "s2")
    changed = body.replace("line 3", "line three")
    new = commit(store, "11:00:00", "New", {
        "own.py": body + "mine too\n", "older.py": changed, "added.py": body + "more\n",
        "moved.py": None, "renamed.py": changed, "gone.py": None, "doc.md": changed,
        "new.py": "-- a/x\n"}, "s2", trailer=True)
    commit(store, "12:00:00", "By hand", {"older.py": "by hand\n"})
    assert own != old
    assert rc.candidates(store) == [rc.Case(new, "older.py", "older.py", [old]),
                                    rc.Case(new, "renamed.py", "moved.py", [old])]


def test_the_choice_is_fixed_and_takes_at_most_three_of_a_commit():
    found = [rc.Case(f"c{c}", f"f{n}.py", f"f{n}.py", ["b"]) for c in range(20) for n in range(9)]
    picked = rc.pick(found)
    assert len(picked) == 40 and picked == rc.pick(found[::-1])
    assert max(sum(p.commit == c.commit for p in picked) for c in picked) == 3
    assert len(rc.pick(found[:9])) == 3


def test_pick_and_write_make_one_file_for_each_case(store, tmp_path, capsys):
    out = tmp_path / "out"
    old = commit(store, "10:00:00", "Uploader retry and backoff",
                 {"uploader.py": "wait = 1\nretry = 3\n"}, "s1")
    plain = commit(store, "10:10:00", "A table of colours", {"colours.py": "red = 1\n"}, "s1")
    new = commit(store, "11:00:00", "Fewer attempts",
                 {"uploader.py": "wait = 1\nretry = 2\n", "colours.py": "red = 2\n"}, "s2")
    args = ["--repo", str(store.root), "--out", str(out)]
    assert rc.main(["write", *args]) == 1  # nothing picked yet
    assert rc.main(["pick", *args]) == 0
    assert RETRY not in (out / "cases.json").read_text()
    assert rc.main(["pick", *args]) == 1  # the cases stay
    assert rc.main(["write", *args]) == 0
    assert "2 case files, 1 with a reason" in capsys.readouterr().out
    text = {("uploader" if "`uploader.py`" in t else "colours"): t
            for t in (p.read_text() for p in out.glob("case-*.md"))}
    assert f"> {RETRY}" in text["uploader"] and old[:12] in text["uploader"]
    assert "-retry = 3\n+retry = 2" in text["uploader"] and "    2 retry = 3" in text["uploader"]
    assert plain in text["uploader"] and new in text["uploader"]  # parent and commit
    assert "There is no reason to show." in text["colours"]
    assert run_git(out / "clone", "show", f"{plain}:colours.py") == "red = 1\n"
    assert not store.index.exists()  # the repository's own index is left alone
    assert rc.main(["write", *args]) == 1


@pytest.mark.parametrize("own", [True, False])
def test_the_output_never_goes_into_a_repository(store, own):
    folder = rc.ROOT if own else store.root
    with pytest.raises(SystemExit):
        rc.main(["pick", "--repo", str(store.root), "--out", str(folder / "out")])
