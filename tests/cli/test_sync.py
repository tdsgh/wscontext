import json

from cli_support import add_session, isolated_git, spawned  # noqa: F401
from conftest import run_git
from test_init import ctx

from wscontext.history.branch import commit_paths
from wscontext.store.paths import StorePaths


def _setup(a, capsys):
    ctx(capsys, "sync", "--setup")  # fetches, so state/sync.json holds a fetch entry
    store = StorePaths.resolve(a)
    commit_paths(store, add_session(store, "sess-one"), "session sess-one")
    return store


def _state(store):
    return json.loads((store.state / "sync.json").read_text())


def test_sync_pushes_without_fetching_first(shared_remote, monkeypatch, spawned, capsys):
    bare, a, _ = shared_remote
    monkeypatch.chdir(a)
    store = _setup(a, capsys)
    fetch_entry = _state(store)["fetch"]
    code, out, _ = ctx(capsys, "sync")
    assert code == 0 and "pushed history to origin" in out
    assert _state(store)["fetch"] == fetch_entry  # one connection: a passphrase is asked for once
    assert run_git(bare, "rev-parse", "--verify", "wscontext/history").strip()


def test_failed_push_without_a_terminal_names_the_terminal_step(shared_remote, monkeypatch, spawned, capsys):
    _, a, _ = shared_remote
    monkeypatch.chdir(a)
    _setup(a, capsys)
    run_git(a, "remote", "set-url", "origin", str(a.parent / "missing.git"))
    code, _, err = ctx(capsys, "sync")
    assert code == 1 and "push to origin failed" in err
    assert "run `ctx sync` in a terminal outside Claude Code" in err
