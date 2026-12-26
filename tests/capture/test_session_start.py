import io
import json
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "index"))
from index_support import add_commit, add_session, store  # noqa: F401  (fixtures)
from support import capture_on, hook, transcript  # noqa: F401  (fixtures)

from wscontext.capture import brief, dispatch, worker
from wscontext.capture.state import read_json, turn_state_path
from wscontext.config import HookConfig, load_config
from wscontext.graph import build as graph_build, db as graph_db, start, worker as graph_worker
from wscontext.index import build

pytestmark = pytest.mark.usefixtures("capture_on", "graph_starts")


@pytest.fixture
def graph_starts(monkeypatch) -> list[list[str]]:
    """The starts of the graph worker, which does not run."""
    real, calls = worker.spawn_worker, []

    def spawn(args, cwd, module="wscontext.capture.worker"):
        if module == "wscontext.graph.worker":
            calls.append(args)
        else:
            real(args, cwd, module)

    monkeypatch.setattr(worker, "spawn_worker", spawn)
    return calls


def settings(store, text):
    (store.root / ".wscontext").mkdir(exist_ok=True)
    (store.root / ".wscontext" / "config.toml").write_text(text)


@pytest.mark.parametrize("source", ["startup", "clear", "compact", "resume", "fork"])
def test_a_session_start_gives_the_agent_no_text(store, source):
    """What the session-start brief of 0.7.0 was built from: work on the branch, a linked commit and
    an earlier session that touched a file with uncommitted changes."""
    add_session(store, "11111111-aaaa", [("fix the login redirect", "done", "")], files=["a.txt"])
    add_commit(store, "fix login redirect", ["11111111-aaaa"])
    build.refresh(store)
    (store.root / "a.txt").write_text("changed\n")
    settings(store, "[retrieval]\nbrief = true\n")
    entry = dispatch.run("SessionStart", json.dumps(
        {"session_id": "sess-new", "cwd": str(store.root), "source": source}))
    assert entry["ok"] and "output" not in entry
    state = read_json(turn_state_path(store, "sess-new"))
    assert "retrieval" not in state and "brief_tokens" not in state


@pytest.mark.parametrize("graph", ["missing", "format 3", "current"])
def test_a_session_start_builds_a_graph_that_is_missing_or_old(store, graph_starts, graph):
    if graph != "missing":
        graph_build.refresh(store, load_config(store.root))
        conn = graph_db.connect(store)
        if graph == "format 3":
            conn.execute("UPDATE meta SET value='3' WHERE key='schema_version'")
        conn.close()
    started = json.dumps({"session_id": "s1", "cwd": str(store.root), "source": "startup"})
    for _ in range(2):  # two sessions at once start one worker
        assert dispatch.run("SessionStart", started)["ok"]
    assert graph_starts == ([] if graph == "current" else [["refresh", str(store.root)]])
    assert start.usable(store) == (graph == "current")
    if graph_starts:
        graph_worker.main(graph_starts[0])
        assert start.usable(store)


def test_a_slow_prompt_brief_is_not_given_and_the_hook_stays_in_budget(
        store, fixed_values, monkeypatch, capsys):
    fixed_values(hooks=HookConfig(time_budget_ms=150))
    monkeypatch.setattr(brief, "build_prompt", lambda *a: time.sleep(3) or ("late", []))
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(
        {"session_id": "s1", "cwd": str(store.root), "prompt": "rotate the keys"})))
    started = time.monotonic()
    assert dispatch.main(["UserPromptSubmit"]) == 0
    assert time.monotonic() - started < 2
    assert capsys.readouterr().out == ""
    assert "timeout" in (store.logs / "hooks.jsonl").read_text()


def test_copy_and_final_index_the_session_and_a_failure_does_not_fail_the_copy(
        hook, monkeypatch):
    store = hook.store
    hook("SessionStart", "session_start")
    hook("Stop", "stop")
    assert list((store.raw / "sessions").glob("*-sess-cap1.jsonl"))
    from wscontext.index.db import connect
    conn = connect(store, readonly=True)
    assert conn.execute("SELECT count(*) FROM sessions").fetchone()[0] == 1
    conn.close()

    def boom(*a, **k):
        raise RuntimeError("index down")

    monkeypatch.setattr(worker.index_build, "index_session", boom)
    hook("Stop", "stop")
    lines = [json.loads(x) for x in (store.logs / "hooks.jsonl").read_text().splitlines()]
    last = [x for x in lines if x["event"] == "worker:copy"][-1]
    assert last["ok"] is False
    assert "index: RuntimeError: index down" in last["error"] and last["redactions"] >= 1


def test_index_kept_current_when_an_old_file_switched_retrieval_off(hook, monkeypatch):
    settings(hook.store, "[retrieval]\nenabled = false\n")
    hook("Stop", "stop")
    assert (hook.store.index / "history.db").exists()


def test_a_fetch_that_changed_history_refreshes_the_index(store, monkeypatch):
    calls = []
    monkeypatch.setattr(worker.sync, "fetch", lambda s, c: True)
    monkeypatch.setattr(worker.index_build, "refresh", lambda s, **kw: calls.append(s))
    worker.run("fetch", "s1", "", str(store.root))
    monkeypatch.setattr(worker.sync, "fetch", lambda s, c: False)
    worker.run("fetch", "s1", "", str(store.root))
    assert len(calls) == 1
