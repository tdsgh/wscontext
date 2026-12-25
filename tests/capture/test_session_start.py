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
from wscontext.index import build
from wscontext.store.records import read_session

pytestmark = pytest.mark.usefixtures("capture_on")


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
    assert state["retrieval"] is True and "brief_tokens" not in state


def test_a_slow_prompt_brief_is_not_given_and_the_hook_stays_in_budget(store, monkeypatch, capsys):
    settings(store, "[hooks]\ntime_budget_ms = 150\n")
    monkeypatch.setattr(brief, "build_prompt", lambda *a: time.sleep(3) or ("late", []))
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(
        {"session_id": "s1", "cwd": str(store.root), "prompt": "rotate the keys"})))
    started = time.monotonic()
    assert dispatch.main(["UserPromptSubmit"]) == 0
    assert time.monotonic() - started < 2
    assert capsys.readouterr().out == ""
    assert "timeout" in (store.logs / "hooks.jsonl").read_text()


def test_record_says_whether_retrieval_was_on(hook, git_repo):
    store = hook.store
    settings(store, "[retrieval]\nenabled = false\n")
    hook("SessionStart", "session_start")
    hook("SessionEnd", "session_end")
    record = read_session(store, "sess-cap1")
    assert record.retrieval is False and record.brief_tokens is None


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


def test_index_kept_current_when_retrieval_is_off(hook, monkeypatch):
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
