"""Decision records of versions before 0.8.0: nothing reads, shows or rewrites them any more, and
only `ctx forget` and `ctx uninstall --data` delete them."""

import ast
import json
import shutil
import sqlite3
from pathlib import Path

from cli_support import add_session, run_json, spawned, world  # noqa: F401
from conftest import branch_blob, put_store_file, run_git

from wscontext.capture.brief import build_prompt
from wscontext.cli.main import main
from wscontext.config import Config, SyncConfig
from wscontext.history import sync
from wscontext.history.branch import commit_paths, ls_blobs, read_tip
from wscontext.index.build import refresh
from wscontext.index.db import SCHEMA_VERSION, connect, db_path
from wscontext.store.paths import StorePaths

ON = Config(sync=SyncConfig(remote="origin", fetch_throttle_seconds=0))
CORPUS = Path(__file__).resolve().parents[2] / "eval" / "stage2" / "corpus" / "records"
RUN = "20261121T100000Z-aaaaaa"
EVENT = "records/decision-events/20261122T100000Z-bbbbbb.json"
REVIEWED = "---\nid: {id}\n---\n\nUse the quokka protocol.\n"


def run_file(sid: str, run: str = RUN) -> str:
    return f"records/decisions/{sid}/{run}.json"


def record(sid: str, run: str = RUN) -> bytes:
    """A run file as 0.7.0 wrote it, with two records that share a word no session has."""
    return (json.dumps({"schema_version": 1, "run": run, "source": sid, "source_kind": "session",
                        "decisions": [{"id": f"{run}-{n}", "text": f"Use the quokka protocol, part {n}.",
                                       "files": ["src/app.py"], "source": sid} for n in (1, 2)]},
                       indent=2) + "\n").encode()


def put(store: StorePaths, sid: str, run: str = RUN) -> Path:
    path = put_store_file(store.local, run_file(sid, run), record(sid, run))
    commit_paths(store, [path], "decision records")
    return path


def reviewed(root: Path) -> Path:
    path = root / ".wscontext" / "decisions" / f"{RUN}-1.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(REVIEWED.format(id=f"{RUN}-1"), encoding="utf-8")
    return path


def test_forget_removes_the_records_of_its_session_only(world, capsys):
    store = world.store
    commit_paths(store, add_session(store, "sess-two"), "sess-two")
    mine, other = put(store, "sess-one"), put(store, "sess-two", "20261121T110000Z-cccccc")
    event = put_store_file(store.local, EVENT, b'{"kind": "reject"}\n')
    commit_paths(store, [event], "event")
    accepted = reviewed(world.repo)
    before = accepted.read_bytes()
    code, out, _ = world.ctx(capsys, "forget", "sess-one")
    assert code == 0, out
    assert not mine.parent.exists()
    kept = other.relative_to(store.local).as_posix()
    on_ref = ls_blobs(store, read_tip(store))
    assert not [p for p in on_ref if "sess-one" in p]
    assert {kept, EVENT} <= set(on_ref)
    assert other.read_bytes() == record("sess-two", "20261121T110000Z-cccccc")
    assert event.read_bytes() == b'{"kind": "reject"}\n'
    assert accepted.read_bytes() == before


def test_records_from_a_remote_are_kept_and_pushed_on_unchanged(shared_remote, monkeypatch, capsys):
    bare, a, b = shared_remote
    sa, sb = StorePaths.resolve(a), StorePaths.resolve(b)
    commit_paths(sa, add_session(sa, "sess-a"), "sess-a")
    put(sa, "sess-a")
    commit_paths(sa, [put_store_file(sa.local, EVENT, b'{"kind": "reject"}\n')], "event")
    assert sync.push(sa, ON)
    assert sync.fetch(sb, ON)
    held = sb.local / run_file("sess-a")
    assert held.read_bytes() == record("sess-a")
    # the other clone works on: it indexes, searches, captures a session and pushes
    monkeypatch.chdir(b)
    assert main(["find", "retry"]) == 0
    commit_paths(sb, add_session(sb, "sess-b"), "sess-b")
    assert sync.push(sb, ON)
    assert held.read_bytes() == record("sess-a")
    tip = "refs/wscontext/history"
    assert "records/sessions/sess-b.json" in run_git(bare, "ls-tree", "-r", "--name-only", tip)
    assert branch_blob(bare, tip, run_file("sess-a")) == record("sess-a")
    assert branch_blob(bare, tip, EVENT) == b'{"kind": "reject"}\n'


def test_accepted_records_in_the_repository_are_never_touched(world, capsys):
    path = reviewed(world.repo)
    # words only: a search by meaning would claim the model download, which holds the deletion
    (world.repo / ".wscontext" / "config.toml").write_text("[search]\nsemantic = false\n")
    before = path.read_bytes(), path.stat().st_mtime_ns
    put(world.store, "sess-one")
    for argv in (["find", "quokka"], ["why", "src/app.py:1"], ["show", f"{RUN}-1"], ["rebuild", "--index"],
                 ["forget", "sess-one"], ["uninstall"]):
        world.ctx(capsys, *argv)
        assert (path.read_bytes(), path.stat().st_mtime_ns) == before, argv
    token = world.ctx(capsys, "uninstall", "--data")[1].rsplit("--offer ", 1)[1].strip()
    code, out, err = world.ctx(capsys, "uninstall", "--data", "--offer", token)
    assert code == 0, out + err
    assert not world.store.records.exists()
    assert (path.read_bytes(), path.stat().st_mtime_ns) == before


def test_no_command_shows_a_record(world, capsys):
    put(world.store, "sess-one")
    reviewed(world.repo)
    assert run_json(world, capsys, "find", "quokka")["results"] == []
    assert "decisions" not in run_json(world, capsys, "find", "retry")
    assert {b["type"] for b in run_json(world, capsys, "why", "src/app.py:1")["results"]} == {"commit"}
    shown = run_json(world, capsys, "show", "sess-one")
    assert "quokka" not in json.dumps(shown)
    code = None
    try:
        world.ctx(capsys, "find", "--kind", "decision", "quokka")
    except SystemExit as e:
        code = e.code
    assert code == 2


def test_show_says_where_the_file_of_a_record_is(world, capsys):
    path = put(world.store, "sess-one")
    code, out, err = world.ctx(capsys, "show", f"{RUN}-2")
    assert code == 1 and "decision records were removed in 0.8.0" in out + err
    assert str(path) in out + err and "quokka" not in out + err
    accepted = reviewed(world.repo)
    code, out, _ = world.ctx(capsys, "show", f"{RUN}-1", "--json")
    assert code == 1 and json.loads(out)["files"] == [str(accepted), str(path)]
    code, out, err = world.ctx(capsys, "show", "20260101T000000Z-ffffff-1")
    assert code == 1 and "removed in 0.8.0" in out + err
    assert "No file here holds 20260101T000000Z-ffffff-1" in out + err


def test_an_index_of_0_7_0_is_rebuilt_without_the_decision_tables(world):
    put(world.store, "sess-one")
    refresh(world.store)
    conn = sqlite3.connect(db_path(world.store))
    conn.execute("CREATE TABLE decisions(id TEXT PRIMARY KEY)")
    conn.execute("CREATE VIRTUAL TABLE decisions_fts USING fts5(kind UNINDEXED, prompt)")
    conn.execute("INSERT INTO decisions_fts VALUES('decision', 'Use the quokka protocol.')")
    conn.execute("INSERT INTO vectors VALUES(1, 0, 'decision', ?, 'd', x'00')", (f"{RUN}-1",))
    conn.execute("UPDATE meta SET value='6' WHERE key='schema_version'")
    conn.commit()
    conn.close()
    refresh(world.store)
    conn = connect(world.store, readonly=True)
    try:
        assert SCHEMA_VERSION == 8
        assert conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone() == ("8",)
        assert not [n for n, in conn.execute("SELECT name FROM sqlite_master") if "decision" in n]
        assert conn.execute("SELECT count(*) FROM vectors WHERE kind='decision'").fetchone() == (0,)
        assert conn.execute("SELECT count(*) FROM docs_fts WHERE kind='session'").fetchone()[0] > 0
        assert conn.execute("SELECT count(*) FROM docs_fts WHERE kind='decision'").fetchone() == (0,)
    finally:
        conn.close()
    assert build_prompt(world.store, Config(), "none", "the quokka protocol, part one") is None


def test_the_records_of_the_eval_corpus_index_to_nothing(world):
    """Real run and event files of 0.7.0, with sessions that are not in this store."""
    for name in ("decisions", "decision-events"):
        shutil.copytree(CORPUS / name, world.store.records / name)
    refresh(world.store)
    conn = connect(world.store, readonly=True)
    try:
        assert {k for k, in conn.execute("SELECT DISTINCT kind FROM docs_fts")} <= {"session", "commit"}
        assert not [p for p, in conn.execute("SELECT path FROM sources") if "decision" in p]
    finally:
        conn.close()


def test_nothing_in_the_source_starts_claude():
    """The distiller was the only code that ran Claude Code. A command names its program in a string
    of its own, so no string of the package is the name of the `claude` executable."""
    src = Path(__file__).resolve().parents[2] / "src" / "wscontext"
    named = [f"{path.relative_to(src).as_posix()}:{node.lineno}"
             for path in sorted(src.rglob("*.py"))
             for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
             if isinstance(node, ast.Constant) and node.value in ("claude", "claude.exe", "claude.cmd")]
    assert named == []
